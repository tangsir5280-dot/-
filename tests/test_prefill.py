import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import bidcheck
from bidcheck.announcement import parse_announcement


NOTICE = (Path(__file__).parent / "fixtures/ggzy_notice.txt").read_text("utf8")


class AnnouncementTests(unittest.TestCase):
    def test_shandong_notice(self):
        p = parse_announcement(NOTICE)
        self.assertEqual(p["purchaser"], "山东画报出版社有限公司")
        self.assertEqual(p["agency"], "山东俊艺丰项目管理有限公司")
        self.assertEqual(p["bid_deadline"], "2026-12-18 09:30")
        self.assertEqual(p["budget"], "700000")
        self.assertEqual(p["ceiling_reference"], "700000")
        self.assertEqual(p["price_ceiling"], "")
        self.assertEqual(p["project_number"], "")

    def test_other_formats(self):
        samples = [
            ("招标人：\n名称：东城文化馆\n招标代理机构：海风咨询\n招标编号：ＤＣ－００２\n"
             "投标截止时间：2026年12月8日9时05分\n预算：2.5万元，最高限价：24,000元",
             ("东城文化馆", "海风咨询", "DC-002", "2026-12-08 09:05", "25000", "24000")),
            ("采购单位\n名 称：南山中学\n代理机构信息\n名称：南城招标\n采购编号: NS001\n"
             "开标时间:2027/1/3 8:00\n采购预算（元）：100,000.80\n最高限价（如有）：9.1万元",
             ("南山中学", "南城招标", "NS001", "2027-01-03 08:00", "100000.8", "91000")),
            ("采购人信息： 名称：北区医院 地址：北街\n采购代理机构名称：公正公司\n项目编号：A_12/1\n"
             "开标时间：2027-05-08 13:00\n提交投标文件截止时间：2027.05.08 10：30：00\n"
             "预算金额：人民币80000元；最高投标限价为7.25万元",
             ("北区医院", "公正公司", "A_12/1", "2027-05-08 10:30", "80000", "72500")),
            ("采购人：西山大学；代理机构：明月咨询\n项目编号：2027-003\n"
             "请于2027年6月1日14时30分（北京时间）前递交投标文件。\n最高限价（万元）：8.005",
             ("西山大学", "明月咨询", "2027-003", "2027-06-01 14:30", "", "80050")),
        ]
        for text, expected in samples:
            with self.subTest(text=text):
                result = parse_announcement(text)
                self.assertEqual(tuple(result[k] for k in (
                    "purchaser", "agency", "project_number", "bid_deadline", "budget", "price_ceiling"
                )), expected)
                self.assertEqual(result["ceiling_reference"], "")

    def test_project_code_and_submission_heading(self):
        url = "https://example.invalid/AB/12345"
        self.assertEqual(parse_announcement(url)["project_number"], "")
        p = parse_announcement(
            "公告编号：GG-001\n项目编号：XZ-123\n响应文件提交\n截止时间（北京时间）：2027-06-21 10:30"
        )
        self.assertEqual(p["project_number"], "XZ-123")
        self.assertEqual(p["bid_deadline"], "2027-06-21 10:30")

    def test_ignore_unrelated_dates_and_incomplete_labels(self):
        text = ("采购文件领取截止时间：2027-03-01 17:00:00\n发布时间：2027-02-01 10:00\n"
                "递交截止时间：2027-02-29 10:00\n采购人信息：\n地址：东城\n"
                "采购代理机构：\n联系电话：0123456\n预算金额：待定\n文件费300元")
        self.assertFalse(any(parse_announcement(text).values()))


class PrefillTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.db = root / "data/radar.db"
        self.db.parent.mkdir()
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript("""
                CREATE TABLE tenders(id TEXT PRIMARY KEY, title, buyer, region, url, deadline, category);
                INSERT INTO tenders VALUES('ggzy:1','宣传片制作','原采购人','山东','','','视频');
            """)
        bidcheck.init(self.db)
        self.folder = root / "标书/不同目录名"
        self.folder.mkdir(parents=True)
        (self.folder / ".id").write_text("ggzy:1\n", encoding="utf8")
        (self.folder / "公告.txt").write_text(NOTICE, encoding="utf-8-sig")

    def test_local_lookup_sources_and_override(self):
        def prefill(**kw):
            return bidcheck.call(self.db, "prefill", project_id="ggzy:1", **kw)

        project = prefill()
        self.assertEqual(project["bid_deadline"], "2026-12-18 09:30")
        self.assertEqual(project["purchaser"], "山东画报出版社有限公司")
        self.assertEqual(set(project["sources"]), set(project) - {"sources"})
        self.assertEqual(project["sources"]["region"], "标讯库")
        self.assertEqual(project["sources"]["purchaser"], "公告原文")
        self.assertEqual(project["sources"]["price_ceiling"], "空")
        self.assertEqual(project["sources"]["ceiling_reference"], "公告原文")
        pasted = prefill(announcement="采购人：新采购人")
        self.assertEqual(pasted["purchaser"], "新采购人")
        self.assertEqual(pasted["budget"], "")
        (self.folder / ".id").write_text("ggzy:10")
        self.assertEqual(prefill()["purchaser"], "原采购人")
        (self.folder / ".id").write_text("ggzy:1")
        notice = self.folder / "公告.txt"
        target = notice.rename(self.folder.parent / "原文.txt")
        notice.symlink_to(target)
        self.assertEqual(prefill()["purchaser"], "原采购人")

    def test_draft_keeps_reviewed_values_and_never_promotes_budget(self):
        for limit in (None, "650000"):
            with self.subTest(limit=limit):
                order = bidcheck.call(self.db, "draft", project_id="ggzy:1", customer_id="客户",
                                      purchaser="审核后采购人", price_ceiling=limit)
                self.assertEqual(order["purchaser"], "审核后采购人")
                snap = bidcheck.call(self.db, "snapshot", order_id=order["order_id"])
                self.assertEqual(snap["project"]["agency"], "山东俊艺丰项目管理有限公司")
                self.assertEqual(snap["project"]["budget"], "700000")
                self.assertEqual(snap["project"]["price_ceiling"], limit)
