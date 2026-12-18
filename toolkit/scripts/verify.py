"""自检仅使用临时示范副本，需要 soffice 或 libreoffice 命令。"""
from pathlib import Path
from shutil import which
from subprocess import run
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from docx import Document
from openpyxl import load_workbook

from plan import ARTICLES, BANNED, MATERIALS, OUT, rules

BOOK = OUT / "投标体检检查表.xlsx"
TABS = ["100条规则", "风险统计", "报价复算", "整改复查", "独家冲突登记", "订单登记"]


def documents():
    for name, terms in {
        "投标体检报告模板": [f"{i:02}　" for i in range(1, 13)],
        "客户资料收集表": BANNED + [r[1] for r in MATERIALS],
        "报价单": ["199元", "499元", "999元", "标准版　主推"],
        "服务协议": [title for title, _ in ARTICLES],
    }.items():
        path = OUT / (name + ".docx")
        assert ZipFile(path).testzip() is None
        doc = Document(path)
        content = "\n".join(p.text for p in doc.paragraphs)
        content += "\n".join(c.text for t in doc.tables for r in t.rows for c in r.cells)
        assert all(x in content for x in terms), name
        print(name, "打开及内容核验通过")


def examples(tmp):
    assert ZipFile(BOOK).testzip() is None
    w = load_workbook(BOOK)
    assert w.sheetnames == TABS
    s = w.worksheets[0]
    assert [list(row) for row in s.iter_rows(min_row=5, max_col=6, values_only=True)] == rules()
    assert len(s.data_validations.dataValidation) >= 4 and len(s.conditional_formatting) >= 2
    assert len(w["订单登记"]["A"][4:]) == 10
    for i, result in [(5, "未通过"), (6, "未通过"), (7, "未提供"),
                      (8, "已通过"), (9, "不适用"), (104, "部分响应")]:
        s[f"G{i}"] = "不适用" if i == 9 else "适用"
        s[f"H{i}"] = result
    s["L104"] = "橙"
    reg = w["独家冲突登记"]
    reg["A5"], reg["A6"], reg["A204"] = "示范-abc 01", "示范02", "示范ABC01"
    p = w["报价复算"]
    p["B4"], p["B5"] = 298000, 300000
    for i, amount in zip((9, 155, 308), (10000, 8000, 6500)):
        p[f"B{i}"], p[f"E{i}"], p[f"F{i}"] = "示范", 12, amount
    p["G9"], p["J9"] = 120001, 9999
    w.save(tmp / "示范差额.xlsx")
    s["P6"] = "已完成两遍复核"
    p["B4"], p["F308"] = 301000, 8000
    w.save(tmp / "示范超限.xlsx")
    p["B4"], p["F308"] = 300000, None
    w.save(tmp / "示范缺项.xlsx")
    p["F308"] = 0
    w.save(tmp / "示范零价.xlsx")


def verify(tmp):
    app = which("soffice") or which("libreoffice")
    if not app:
        raise RuntimeError("公式实测需要安装 LibreOffice 并将 soffice 加入命令路径")
    dest = tmp / "复算"
    dest.mkdir()
    run([app, "-env:UserInstallation=" + (tmp / "profile").as_uri(), "--headless",
         "--convert-to", "xlsx", "--outdir", dest, BOOK, *tmp.glob("*.xlsx")],
        check=True, timeout=300)
    for name, expected in {
        BOOK.stem: {"B6": None, "G4": "待确认", "D5": None},
        "示范差额": {"H9": 120000, "H155": 96000, "H308": 78000, "I9": 1, "K9": "超限",
                 "B6": 294000, "D5": 4000, "D6": 6000, "G4": "未超限", "G5": "未超限"},
        "示范超限": {"G4": "超限", "G5": "超限", "D5": -11000},
        "示范缺项": {"D4": 1, "B6": "待补齐", "D5": None, "G4": "未超限", "G5": "待确认"},
        "示范零价": {"M308": "核对非正数", "H308": 0, "B6": 216000},
    }.items():
        w = load_workbook(dest / (name + ".xlsx"), data_only=True)
        assert not any(c.data_type == "e" for s in w for row in s for c in row), name
        for key, value in expected.items():
            result = w["报价复算"][key].value
            assert result == value, (name, key, result, value)
        stats = w["风险统计"]
        assert stats["B17"].value == 100
        if name.startswith("示范"):
            assert [c.value for c in stats[17][2:10]] == [1, 1, 1, 1, 4, 1, 1, 94]
            assert stats["G5"].value == 3 and stats["D16"].value == 1
            assert stats["K17"].value == int(name == "示范差额")
            reg = w["独家冲突登记"]
            assert reg["C5"].value == reg["C204"].value == "重复，暂停接单"
            assert reg["C6"].value == "未重复，仍须核实"
        else:
            assert stats["G17"].value == 0 and stats["J17"].value == 100
        print(name, "公式重算通过")


if __name__ == "__main__":
    documents()
    with TemporaryDirectory() as folder:
        root = Path(folder)
        examples(root)
        verify(root)
