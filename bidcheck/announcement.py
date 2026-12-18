"""公告文本解析。金额用十进制元字符串，时间按公告当地时间精确到分钟。"""

import re
import unicodedata
from datetime import datetime
from decimal import Decimal


def fold_separators(value):
    # 统一 Unicode 破折号以及常见点号、斜杠和连接符，保留其他符号的语义。
    return "".join(
        "-" if unicodedata.category(c) in ("Pd", "Pc") or c in r".·•。/\⁄∕−" else c
        for c in value
    )


def parse_number(text):
    original = unicodedata.normalize("NFKC", text)
    text = fold_separators(original)
    # 同一公告可能还标有公告编号、交易编号，优先取采购项目本身的编号。
    code = r"\s*:?\s*([A-Za-z0-9\[\]【】()〔〕-]*\d[A-Za-z0-9-]*)"
    m = re.search(r"(?:项目|采购|招标)(?:编号|号)" + code, text)
    if not m:
        m = re.search(r"(?:公告号|编号)" + code, text)
    if not m:
        # 缺少编号标签时，字母和数字间必须有分隔符，避免误识别 ISO9001 等名称。
        m = re.search(
            r"(?<![A-Za-z0-9])([A-Za-z]{2,12}-[0-9]{3,}(?:-[A-Za-z0-9]+)*)(?![A-Za-z0-9])", text
        )
    if not m:
        return ""
    # 分隔符折叠仅用于定位，预填和报告仍保留原编号的分隔符。
    start = m.start(1)
    return original[start : start + len(m[1].rstrip("-"))]


def organization(text, label):
    # “采购人信息：名称：…” 与 “采购人：…”；不把下一栏地址、联系人当名称。
    pattern = (
        rf"(?:{label})(?:信息)?[ \t]*"
        r"(?::?\s*名\s*称\s*:|:|\n)\s*([^\n;。]+)"
    )
    for match in re.finditer(pattern, text):
        value = re.split(
            r"(?:地\s*址|联系人|联系方式|联系电话|电话|(?:采购|招标)?代理机构|"
            r"项目编号|采购编号|招标编号|递交截止时间|开标时间|预算金额|最高限价)\s*:",
            match[1], maxsplit=1,
        )[0].strip(" ,、")
        if 2 <= len(value) <= 120 and ":" not in value and value not in ("名称", "信息"):
            return value
    return ""


STAMP = (
    r"(\d{4})\s*[-年/.]\s*(\d{1,2})\s*[-月/.]\s*(\d{1,2})\s*日?\s*"
    r"(\d{1,2})\s*[:时点]\s*(\d{1,2})(?!\d)\s*分?"
)
TIME_LABEL = r"\s*(?:\(北京时间\)\s*)?(?:为|是)?\s*:?\s*(?:\(北京时间\)\s*)?"


def deadline(text):
    # 优先递交时间；不能把“采购文件领取截止时间”或发布时间当作开标时间。
    for pattern in (
        r"(?:递交|提交|投标|响应|上传)(?:投标|响应)?(?:文件)?的?\s*截止(?:时间|日期)?" + TIME_LABEL + STAMP,
        STAMP + r"\s*(?:\(北京时间\))?\s*前(?:递交|提交|上传)(?:投标|响应)文件",
        r"开标(?:截止)?(?:日期|时间)(?:和地点)?" + TIME_LABEL + STAMP,
    ):
        for match in re.finditer(pattern, text):
            try:
                return datetime(*map(int, match.groups())).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                continue
    return ""


def amount(text, label):
    match = re.search(
        rf"(?:{label})\s*(?:\((万元|元|如有)\))?\s*(?:为|:)?\s*(?:人民币|¥)?\s*"
        r"(\d{1,3}(?:,\d{3}){1,5}|\d{1,18})(\.\d{1,10})?(?!\d|[.,]\d)\s*(万元|元)?",
        text,
    )
    if not match:
        return ""
    unit = match[4] or match[1]
    if unit not in ("万元", "元"):
        return ""
    yuan = Decimal(match[2].replace(",", "") + (match[3] or ""))
    return format((yuan * (10000 if unit == "万元" else 1)).normalize(), "f")


def parse_announcement(text):
    text = unicodedata.normalize("NFKC", text).replace("\r", "\n")
    text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    text = re.sub(r"[ \t]+", " ", text)
    budget = amount(text, "预算金额|采购预算|预算")
    ceiling = amount(text, "最高限价|最高投标限价")
    return dict(
        purchaser=organization(text, "采购人|招标人|采购单位"),
        agency=organization(text, "(?:采购|招标)?代理机构"),
        project_number=parse_number(re.sub(r"https?://[^\s，,。；;]+", "", text)),
        bid_deadline=deadline(text),
        budget=budget,
        price_ceiling=ceiling,
        ceiling_reference=budget if not ceiling else "",
    )
