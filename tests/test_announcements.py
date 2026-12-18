"""附件顺序编号。保留 URL 和原文版式，隐去联系人、电话和邮箱。"""

import unittest
from pathlib import Path

from bidcheck.announcement import parse_announcement


FIXTURES = Path(__file__).parent / "fixtures"
SAMPLES = {
    # 采购人、代理机构、项目编号、递交截止时间、预算、最高限价。金额单位为元。
    "重庆市_01": ("重庆市巴南区人民政府南泉街道办事处", "重庆夔强工程咨询有限公司",
               "BNQ26C00082", "2026-12-29 10:00", "1400000", "1400000"),
    "重庆市_02": ("重庆市双桥经济技术开发区开发投资集团有限公司", "重庆招标采购(集团)有限责任公司",
               "", "2027-01-20 10:30", "", ""),
    "重庆市_03": ("重庆市公安局", "重庆大家智方科技有限公司",
               "CQS26C03629", "2026-12-24 10:00", "780000", "738900"),
    "福建省_04": ("福建福化古雷石油化工有限公司", "", "CL-3100-202611000098",
               "2026-12-09 14:00", "", "120000"),
    "江苏省_05": ("江苏省连云港市人民检察院(机关)", "连云港卓睿工程咨询管理有限公司",
               "JSZC-320700-ZRGL-G2026-0003", "", "1511000", "1511000"),
    "上海市_06": ("", "", "ZHCG2026121702100001", "", "", ""),
    "上海市_07": ("", "", "ZHCG2026121705900001", "", "", ""),
    "四川省_08": ("四川国弘商务服务有限公司", "", "", "2026-12-18 10:00", "", ""),
    "四川省_09": ("南充华西善建置业有限公司", "", "", "2026-12-15 15:00", "", ""),
}


class RegionalNotices(unittest.TestCase):
    def test_local_samples(self):
        for name, fields in SAMPLES.items():
            with self.subTest(name=name):
                raw = (FIXTURES / f"ggzy_{name}.txt").read_text("utf8")
                buyer, agency, number, deadline, budget, ceiling = fields
                self.assertEqual(parse_announcement(raw), dict(
                    purchaser=buyer, agency=agency, project_number=number,
                    bid_deadline=deadline, budget=budget, price_ceiling=ceiling,
                    ceiling_reference="",
                ))

    def test_role_priority_and_prose(self):
        p = parse_announcement("项目业主为甲公司，招标人为乙公司。招标代理机构为丙公司。")
        self.assertEqual((p["purchaser"], p["agency"]), ("乙公司", "丙公司"))
        self.assertEqual(parse_announcement("项目业主为北区医院，建设资金来自自筹。")["purchaser"], "北区医院")
        self.assertEqual(parse_announcement("招 标 人：\n甲公司")["purchaser"], "甲公司")
        for text in ("采购人/采购代理机构可根据现场实际情况延长解密时间。",
                     "采购人信息\n采购人/采购代理机构可根据现场实际情况延长解密时间。",
                     "采购人委托代理机构办理。采购人仅接受电子响应文件。",
                     "招标人为保证公平公正，将统一答疑。",
                     "供应商可登录金海有限公司网站报名。\n采购文件发售截止时间为：2027-01-20 10:30"):
            with self.subTest(text=text):
                self.assertFalse(any(parse_announcement(text).values()))

    def test_explicit_labels(self):
        p = parse_announcement("采购执行编号：ZX-123\n采购项目编号为 ABC123\n"
                               "采购预算金额为：人民币8万元，最高控制价为人民币7.2万元")
        self.assertEqual((p["project_number"], p["budget"], p["price_ceiling"]), ("ABC123", "80000", "72000"))
        for label in ("投标文件接收截止时间", "响应文件开启时间", "开启响应文件时间", "开标时间和地点"):
            with self.subTest(label=label):
                self.assertEqual(parse_announcement(label + "为：2027年2月1日9时30分")["bid_deadline"],
                                 "2027-02-01 09:30")
