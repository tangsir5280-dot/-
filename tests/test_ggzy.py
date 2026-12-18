"""用内存中的 HTML 响应替代网络，覆盖入库、预填及历史补录。"""

import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from email.message import Message
from pathlib import Path
from unittest.mock import Mock, call, patch

import bidcheck
from bidcheck import ggzy
from integration.radar import radar
from scripts import backfill_ggzy_buyer, mark_auctions


URL = "https://www.ggzy.gov.cn/information/deal/html/b/370000/1.html"
HTML = """<html><head><title>采购人：无关单位</title></head>
<body><script>采购人：错误机构</script><style>开标时间：2000-01-01 00:00</style>
<p>项目编号：SD-001</p><div>1、采购人信息：</div>
<table><tr><td>名称：</td><td>山东<span>画报</span>出版社有限公司</td></tr></table>
递交截止时间：2026-12-18&nbsp;09:30:00<br>开标时间：2026-12-18 10:00
</body></html>"""


def response(*args, **kwargs):
    stream = io.BytesIO(HTML.encode())
    stream.headers = Message()
    return stream


class GgzyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = self.base = Path(tmp.name)
        self.db = base / "data/radar.db"
        self.enterContext(patch.multiple(radar, BASE=str(base), DB=str(self.db),
                                         LOG=str(base / "logs/radar.log"), CFG={}))
        opener = self.enterContext(patch("urllib.request.build_opener"))
        self.fetch = opener.return_value.open
        self.fetch.side_effect = response
        self.sleep = self.enterContext(patch("time.sleep"))
        self.conn = self.enterContext(closing(radar.db()))

    def add_row(self, tid, buyer="", deadline="", url=URL):
        row = dict(id=tid, buyer=buyer, deadline=deadline, url=url)
        self.conn.execute("""
            INSERT INTO tenders(id,buyer,deadline,url,note,title,kw)
            VALUES (:id,:buyer,:deadline,:url,'人工备注','宣传片','宣传片')
        """, row)
        self.conn.commit()
        return row

    def test_only_new_kept_ggzy_before_scoring(self):
        self.add_row("ggzy:old")
        (self.base / "config.json").write_text(json.dumps({
            "关键词": ["宣传片"], "排除公告类型词": [], "排除词": ["结果"],
            "保留公告类型词": [],
        }))
        records = [
            dict(id=tid, title=title, url="/information/deal/html/a/370000/1.html")
            for tid, title in (("old", "宣传片"), ("excluded", "宣传片结果"), ("new", "宣传片"))
        ]
        records.extend([
            dict(id="title", title="宣传片设备拍卖公告"),
            dict(id="body", title="资产处置公告", content="拍卖类型：线上 标的名称：设备 起拍价：一万元"),
            dict(id="detail", title="资产处置公告", url="/information/deal/html/a/310000/2.html"),
        ])
        listing = {"data": {"records": records}}

        def detail(request, **kwargs):
            self.assertEqual(self.conn.execute(
                "SELECT count(*) FROM tenders WHERE id='ggzy:detail'").fetchone()[0], 0)
            if request.full_url == URL:
                return response()
            stream = io.BytesIO("<p>拍卖类型：线上</p><p>标的名称：设备</p>起拍价：100元".encode())
            stream.headers = Message()
            return stream

        self.fetch.side_effect = detail

        def score(conn):
            self.assertEqual(self.fetch.call_count, 2)
            self.assertEqual(conn.execute("SELECT count(*) FROM tenders").fetchone()[0], 2)
            return 2

        with (patch.object(sys, "argv", ["radar.py", "--only", "ggzy"]),
              patch.object(radar, "http", return_value=listing),
              patch.object(radar, "score", side_effect=score) as scoring,
              patch.object(radar, "notify"), patch.object(radar, "log")):
            radar.main()
        scoring.assert_called_once()
        self.assertEqual([c.args[0].full_url for c in self.fetch.call_args_list],
                         [URL, URL.replace("370000/1", "310000/2")])
        self.assertEqual(self.conn.execute("SELECT new FROM runs").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT buyer FROM tenders WHERE id='ggzy:old'").fetchone()[0], "")
        bidcheck.init(self.db)
        project = bidcheck.call(self.db, "prefill", project_id="ggzy:new")
        self.assertEqual(project["purchaser"], "山东画报出版社有限公司")
        self.assertEqual(project["bid_deadline"], "2026-12-18 09:30")
        self.assertEqual(project["project_number"], "SD-001")
        for field in ("purchaser", "bid_deadline", "project_number"):
            self.assertEqual(project["sources"][field], "标讯库")

    def test_screening_limit_advances_past_auctions_and_timeouts(self):
        pending = {
            f"ggzy:{i:02d}": dict(id=f"ggzy:{i:02d}", title="器材", url=URL + f"?n={i}",
                               source="ggzy", region="", notice_type="", publish_time="", first_seen="",
                               buyer="", deadline="人工核实", kw="器材")
            for i in range(31)
        }

        def detail(url):
            self.assertFalse(self.conn.in_transaction)
            if url.endswith("?n=0"):
                raise TimeoutError()
            if url.endswith("?n=30"):
                return dict(purchaser="采购方", bid_deadline="2027-01-20 10:30", project_number="")
            return None

        with patch.object(ggzy, "fetch_detail", side_effect=detail) as fetch, patch.object(radar, "log"):
            self.assertEqual(radar.insert_ggzy(self.conn, pending), 0)
            self.assertEqual(fetch.call_count, 30)
            self.assertEqual(radar.insert_ggzy(self.conn, pending), 1)
            self.assertEqual(fetch.call_args_list[30], call(URL + "?n=30"))
        self.assertEqual([tuple(row) for row in self.conn.execute("SELECT id,buyer,deadline FROM tenders")],
                         [("ggzy:30", "采购方", "人工核实")])

    def test_failed_fetch_counts_toward_limit_no_retry(self):
        rows = [self.add_row(f"ggzy:{n}", url=URL + f"?n={n}") for n in range(31)]
        self.fetch.side_effect = [TimeoutError("超时")] + [response() for _ in range(29)]
        log = Mock()
        with patch("random.uniform", return_value=3) as delay:
            ggzy.enrich(self.conn, rows, log)
        self.assertEqual(delay.call_args_list, [call(2, 4)] * 29)
        self.assertEqual(self.sleep.call_args_list, [call(3)] * 29)
        self.assertEqual([c.args[0].full_url for c in self.fetch.call_args_list],
                         [r["url"] for r in rows[:30]])
        log.assert_called_once()
        self.assertEqual(log.call_args.args[1], "ggzy:0")
        empty = self.conn.execute("SELECT id FROM tenders WHERE buyer='' ORDER BY id")
        self.assertEqual([r[0] for r in empty], ["ggzy:0", "ggzy:30"])

    def test_reject_other_hosts_and_non_detail_urls(self):
        for url in (URL.replace("www.ggzy.gov.cn", "example.invalid"), URL.replace("/b/", "/a/")):
            with self.assertRaises(ValueError):
                ggzy.fetch_detail(url)
        self.fetch.assert_not_called()

    def test_backfill_cursor_skips_previous_batch_including_failures(self):
        for i in range(31):
            self.add_row(f"ggzy:{i:02d}", url=URL + f"?n={i}")
        args = ["--db", str(self.db), "--dry-run"]
        self.fetch.side_effect = TimeoutError("超时")
        with redirect_stderr(io.StringIO()) as errors:
            backfill_ggzy_buyer.main(args)
        self.assertEqual(self.fetch.call_count, 30)
        self.assertIn("--after ggzy:29", errors.getvalue())
        self.fetch.side_effect = response
        with redirect_stdout(io.StringIO()) as preview:
            backfill_ggzy_buyer.main(args + ["--after", "ggzy:29"])
        self.assertEqual(self.fetch.call_count, 31)
        self.assertIn("ggzy:30", preview.getvalue())
        self.assertEqual(self.conn.execute("SELECT count(*) FROM tenders WHERE buyer=''").fetchone()[0], 31)

    def test_backfill_read_only_then_apply(self):
        self.add_row("ggzy:1", deadline="已核实")
        self.add_row("ggzy:2", buyer="原采购人")
        self.add_row("ccgp:3")
        args = ["--db", str(self.db)]
        before = self.db.read_bytes()
        with redirect_stdout(io.StringIO()) as out:
            backfill_ggzy_buyer.main(args)
        self.fetch.assert_called_once()
        self.assertIn("山东画报出版社有限公司", out.getvalue())
        self.assertIn("SD-001", out.getvalue())
        self.assertNotIn("deadline", out.getvalue())
        self.assertEqual(before, self.db.read_bytes())
        backfill_ggzy_buyer.main(args + ["--apply"])
        row = self.conn.execute("SELECT buyer, deadline, note FROM tenders WHERE id='ggzy:1'").fetchone()
        self.assertEqual(tuple(row), ("山东画报出版社有限公司", "已核实", "人工备注"))
        self.assertEqual(self.conn.execute("SELECT project_number FROM ggzy_project_number").fetchone()[0],
                         "SD-001")
        backfill_ggzy_buyer.main(args + ["--apply"])
        self.assertEqual(self.fetch.call_count, 2)

    def test_keep_normal_procurement_with_subjects(self):
        radar.CFG.update({"排除公告类型词": [], "排除词": [], "保留公告类型词": []})
        for name in ("上海市_06", "上海市_07", "福建省_04"):
            with self.subTest(name=name):
                raw = (Path(__file__).parent / f"fixtures/ggzy_{name}.txt").read_text("utf8")
                self.assertTrue(radar.keep(dict(title=raw.splitlines()[1], body=raw, notice_type="")))
        self.assertTrue(radar.keep(dict(title="宣传片", body="标的名称：设备。不得拍卖。", notice_type="")))

    def test_mark_auctions_read_only_then_idempotent(self):
        for tid in ("ggzy:title", "ggzy:body", "ggzy:file", "ggzy:normal"):
            self.add_row(tid)
        with self.conn:
            self.conn.execute("UPDATE tenders SET title='设备拍卖公告', status='待定' WHERE id='ggzy:title'")
            self.conn.execute("UPDATE tenders SET note=NULL WHERE id='ggzy:body'")
            self.conn.execute("UPDATE tenders SET note='拍卖自动排除？' WHERE id='ggzy:normal'")
        folder = self.base / "标书/资产处置"
        folder.mkdir(parents=True)
        (folder / ".id").write_text("ggzy:file", encoding="utf8")
        (folder / "公告.txt").write_text("拍卖类型：网络\n标的名称：器材\n起 拍 价：99元", encoding="utf8")
        args = ["--db", str(self.db)]
        before = self.db.read_bytes()
        with redirect_stdout(io.StringIO()) as out:
            mark_auctions.main(args)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(out.getvalue().splitlines(), ["ggzy:file\t宣传片", "ggzy:title\t设备拍卖公告"])
        with self.conn:
            self.conn.execute("ALTER TABLE tenders ADD COLUMN content TEXT")
            self.conn.execute("UPDATE tenders SET content='标的名称：设备 起拍价：1000元' WHERE id='ggzy:body'")
        before = self.db.read_bytes()
        with redirect_stdout(io.StringIO()) as out:
            mark_auctions.main(args + ["--dry-run"])
        self.assertEqual(self.db.read_bytes(), before)
        self.assertIn("ggzy:body", out.getvalue())
        for _ in range(2):
            with redirect_stdout(io.StringIO()):
                mark_auctions.main(args + ["--apply"])
            rows = self.conn.execute("SELECT id,status,note FROM tenders ORDER BY id")
            self.assertEqual([tuple(r) for r in rows], [
                ("ggzy:body", "不投", "[拍卖自动排除]"),
                ("ggzy:file", "不投", "[拍卖自动排除]人工备注"),
                ("ggzy:normal", "新", "拍卖自动排除？"),
                ("ggzy:title", "不投", "[拍卖自动排除]人工备注"),
            ])
        self.fetch.assert_not_called()
