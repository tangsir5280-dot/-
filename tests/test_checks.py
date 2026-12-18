import unittest
import zlib
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from docx import Document

from bidcheck.extract import extract_requirements, read_document
from bidcheck.pricing import calculate, uppercase


class Pricing(unittest.TestCase):
    def test_four_errors_amount_total_uppercase_ceiling(self):
        result = calculate(
            [
                dict(quantity="12", unit_price=p, amount=a, cell=c)
                for p, a, c in [
                    ("10000", "119999", "G9"),
                    ("8000", "96000", "G10"),
                    ("6500", "78000", "G11"),
                ]
            ],
            "301000",
            "人民币贰拾玖万捌仟元整",
            "300000",
            total_cell="报价!F8",
        )
        self.assertEqual(result["difference"], "7000")
        self.assertEqual(result["recalculated_total"], "294000")
        self.assertTrue(result["exceeds_ceiling"])
        self.assertEqual(result["calculation_trace"][0]["difference"], "-1")
        self.assertEqual(
            [(f["rule_id"], f["risk_level"], f["bid_reference"]) for f in result["issues"]],
            [
                ("041", "黄", "G9"),
                ("042", "黄", "报价!F8"),
                ("043", "黄", "报价!F8"),
                ("038", "红", "报价!F8"),
            ],
        )
        self.assertTrue(all(f["review"] == "待人工确认" for f in result["issues"]))

    def test_decimal_precision_and_rounding(self):
        result = calculate(
            [dict(quantity="0.1", unit_price="0.2", amount="0.02")], "0.02", "零元贰分", "0.02"
        )
        self.assertEqual(result["issues"], [])
        result = calculate(
            [dict(quantity=1, unit_price="0.005", amount="0.01")] * 2, "0.01", "零元壹分", "0.01"
        )
        self.assertEqual((result["rounded_line_sum"], result["rounded_total"]), ("0.02", "0.01"))
        self.assertEqual(result["calculation_trace"][0]["difference"], "0.005")

    def test_missing_amount_never_becomes_zero(self):
        result = calculate([dict(quantity="", unit_price="2")], "12", "大写金额未知")
        self.assertIsNone(result["recalculated_total"])
        self.assertIsNone(result["exceeds_ceiling"])
        self.assertTrue(all(f["risk_level"] == "灰" for f in result["issues"]))
        for invalid in ("NaN", "1e100", "=A1"):
            with self.assertRaises(ValueError):
                calculate([{}], invalid)

    def test_chinese_currency(self):
        self.assertEqual(uppercase("人民币叁拾万零壹仟圆整"), 301000)
        self.assertEqual(uppercase("壹亿零叁万零伍元陆角柒分"), Decimal("100030005.67"))
        self.assertEqual(uppercase("零元零贰分"), Decimal("0.02"))
        self.assertIsNone(uppercase("壹佰贰佰元整"))

    def test_corrected_total_alone_exceeds_ceiling(self):
        result = calculate([dict(quantity=2, unit_price=16, amount=32)], 30, "叁拾元整", 30)
        self.assertFalse(result["exceeds_ceiling"])
        self.assertTrue(result["recalculated_exceeds_ceiling"])
        self.assertIn("红", [r["risk_level"] for r in result["issues"]])


class Documents(unittest.TestCase):
    def test_word_table(self):
        doc = Document()
        table = doc.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "最高限价"
        table.cell(0, 1).text = "300000元"
        buf = BytesIO()
        doc.save(buf)
        pages, is_pdf, _ = read_document("清单.docx", buf.getvalue())
        item = extract_requirements(pages, 42, is_pdf)[0]
        self.assertEqual(item["expected_value"], "300000")
        self.assertIsNone(item["source"]["pdf_page"])

    def test_compressed_pdf_page_tree_cmap_and_blank_page(self):
        body = (
            b"""%PDF-1.4
1 0 obj <</Type/Catalog /Pages 2 0 R>> endobj
2 0 obj <</Type/Pages /Kids [4 0 R 3 0 R] /Count 2>> endobj
3 0 obj <</Type/Page /Parent 2 0 R /Resources <</Font <</F1 6 0 R>>>> /Contents 5 0 R>> endobj
4 0 obj <</Type/Page /Parent 2 0 R>> endobj
5 0 obj <</Filter/FlateDecode>> stream
"""
            + zlib.compress(b"BT /F1 12 Tf [<0001> 2 <0002>] TJ ET")
            + b"""
endstream endobj
6 0 obj <</ToUnicode 7 0 R>> endobj
7 0 obj <<>> stream
2 beginbfchar
<0001> <8D44>
<0002> <683C>
endbfchar
endstream endobj
%%EOF"""
        )
        pages, is_pdf, _ = read_document("公告.pdf", body)
        self.assertEqual(pages, ["", "资格"])
        item = extract_requirements(pages, 17, is_pdf)[0]
        self.assertEqual(item["source"]["pdf_page"], 2)
        self.assertEqual(item["type"], "qualification")

    def test_unreadable_pdf(self):
        with self.assertRaises(ValueError):
            read_document("加密.pdf", b"%PDF /Encrypt")

    def test_pdf_budget_counts_cmap_and_pages_per_file(self):
        mapping = b"1 beginbfchar <01> <8D44> endbfchar"
        content = b"BT /F1 12 Tf <01> Tj ET"
        data = (
            b"""%PDF-1.4
1 0 obj <</Type/Catalog /Pages 2 0 R>> endobj
2 0 obj <</Type/Pages /Kids [3 0 R 4 0 R] /Resources <</Font <</F1 5 0 R>>>>>> endobj
3 0 obj <</Type/Page /Contents 6 0 R>> endobj
4 0 obj <</Type/Page /Contents 7 0 R>> endobj
5 0 obj <</ToUnicode 8 0 R>> endobj
6 0 obj <</Filter/FlateDecode>> stream
"""
            + zlib.compress(content)
            + b"\nendstream endobj\n7 0 obj <<>> stream\n"
            + content
            + b"endstream endobj\n8 0 obj <</Filter/FlateDecode>> stream\n"
            + zlib.compress(mapping)
            + b"\nendstream endobj"
        )
        total = len(mapping) + 2 * len(content)
        with patch("bidcheck.limits.MAX_PDF", total):
            for name in ("招标.pdf", "附件.pdf"):
                self.assertEqual(read_document(name, data)[0], ["资", "资"])
        with patch("bidcheck.limits.MAX_PDF", total - 1):
            with self.assertRaisesRegex(ValueError, "解压超限"):
                read_document("超限.pdf", data)
