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
from scripts import backfill_ggzy_buyer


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

    def test_only_new_kept_ggzy_after_scoring(self):
        self.add_row("ggzy:old")
        (self.base / "config.json").write_text(json.dumps({
            "关键词": ["宣传片"], "排除公告类型词": [], "排除词": ["结果"],
            "保留公告类型词": [],
        }))
        records = [
            dict(id=tid, title=title, url="/information/deal/html/a/370000/1.html")
            for tid, title in (("old", "宣传片"), ("excluded", "宣传片结果"), ("new", "宣传片"))
        ]
        listing = {"data": {"records": records}}

        def score(conn):
            self.fetch.assert_not_called()
            self.assertEqual(conn.execute("SELECT count(*) FROM tenders").fetchone()[0], 2)
            return 2

        with (patch.object(sys, "argv", ["radar.py", "--only", "ggzy"]),
              patch.object(radar, "http", return_value=listing),
              patch.object(radar, "score", side_effect=score) as scoring,
              patch.object(radar, "notify"), patch.object(radar, "log")):
            radar.main()
        scoring.assert_called_once()
        self.fetch.assert_called_once()
        self.assertEqual(self.fetch.call_args.args[0].full_url, URL)
        self.assertEqual(self.conn.execute("SELECT buyer FROM tenders WHERE id='ggzy:old'").fetchone()[0], "")
        bidcheck.init(self.db)
        project = bidcheck.call(self.db, "prefill", project_id="ggzy:new")
        self.assertEqual(project["purchaser"], "山东画报出版社有限公司")
        self.assertEqual(project["bid_deadline"], "2026-12-18 09:30")
        self.assertEqual(project["project_number"], "SD-001")
        for field in ("purchaser", "bid_deadline", "project_number"):
            self.assertEqual(project["sources"][field], "标讯库")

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
