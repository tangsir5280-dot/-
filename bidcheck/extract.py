"""文档内容始终作为数据。extract_requirements 是可替换的候选提取接口。"""

import re
import zlib
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.table import Table

from . import pdf
from .pricing import PENDING

PATTERNS = {
    "qualification": r"资格|营业执照|财务|纳税|社保|承诺函",
    "price": r"报价|限价|预算|金额",
    "mandatory": r"★|实质性|必须|不得|无效投标|强制",
    "scoring": r"评分|得分|加分|扣分|\d+\s*分\b",
    "submission": r"签[字章名]|盖章|密封|加密|递交|提交|上传|截止",
    "technical": r"厚度|毫米|mm|规格|参数",
}
PLANS = {199: "BASIC", 499: "STANDARD", 999: "DEEP"}
RISKS = dict(zip("红橙黄灰", ("RED", "ORANGE", "YELLOW", "GRAY"), strict=True))


def read_document(filename, body):
    try:
        if filename.lower().endswith(".pdf"):
            pages = list(pdf.pages(body))
            if not pages:
                raise ValueError("PDF 无可读页面")
            return pages, True, any("�" in p for p in pages)
        if not filename.lower().endswith(".docx"):
            raise ValueError("请选择 docx 或 PDF 招标文件")
        with ZipFile(BytesIO(body)) as archive:
            if sum(i.file_size for i in archive.infolist()) > 64 * 1024**2:
                raise ValueError("文档解压后超过 64 MiB")
            images = any(n.startswith("word/media/") for n in archive.namelist())
        document = Document(BytesIO(body))
        lines = []
        for item in document.iter_inner_content():
            if isinstance(item, Table):
                lines.extend(" ".join(c.text for c in row.cells) for row in item.rows)
            else:
                lines.append(item.text)
        return ["\n".join(lines).strip()], False, images
    except (
        KeyError,
        BadZipFile,
        OverflowError,
        zlib.error,
        RecursionError,
        SyntaxError,
        RuntimeError,
    ) as exc:
        raise ValueError("文件无法解析，请人工核对") from exc


def extract_requirements(pages, file_id, is_pdf):
    candidates = []
    section = None
    latest = {}
    for i, page in enumerate(pages, 1):
        for line in page.splitlines():
            line = line.strip()
            if re.match(r"^第.+?[章节]", line):
                section = line[:100]
            tags = [k for k, pattern in PATTERNS.items() if re.search(pattern, line, re.I)]
            if not tags:
                continue
            mandatory = "mandatory" in tags
            value = re.search(r"(\d+(?:\.\d+)?)\s*(万元|元|毫米|mm|分)", line, re.I)
            op = re.search(r"不低于|不得低于|至少|≥|不超过|不得超过|最高限价|≤", line)
            item = dict(
                id=f"REQ-{file_id}-{len(candidates) + 1:03}",
                type="mandatory" if mandatory else tags[0],
                tags=tags,
                source=dict(
                    file_id=file_id,
                    pdf_page=i if is_pdf else None,
                    printed_page=None,
                    section=section,
                    quote=line,
                ),
                operator=(">=" if op[0] in ("不低于", "不得低于", "至少", "≥") else "<=")
                if op
                else None,
                expected_value=value[1] if value else None,
                unit=value[2] if value else None,
                mandatory=mandatory,
                alternative_allowed=bool(re.search("替代|代替|可免|免予|无需|除外|或提供", line)),
                superseded=False,
                human_review_status="PENDING",
                review=PENDING,
            )
            # 仅将显式更正的同编号条款或同一最高限价标为替代候选。
            clause = re.search(r"第[一二三四五六七八九十\d.]+条|最高限价", line)
            if clause:
                key = (section, clause[0])
                if key in latest and re.search("更正|调整为|变更为", line):
                    latest[key]["superseded"] = True
                latest[key] = item
            candidates.append(item)
    return candidates


def compare(item, *, response_mm=None, commitment_covers=False, legible=True):
    """人工指定本条响应值或核实过的替代范围后给出提示。"""
    result = dict(review=PENDING, risk=None, status="UNKNOWN")
    if not legible:
        result.update(risk="灰", note="证据不清，需补充可读材料")
    elif item["superseded"]:
        result.update(status="NOT_APPLICABLE", note="请按最新更正核对")
    elif commitment_covers and item["alternative_allowed"] and "qualification" in item["tags"]:
        result.update(note="承诺函覆盖此项，需核实格式和签署，不单列缺件")
    elif response_mm is not None and (item["unit"] or "").lower() in ("mm", "毫米"):
        from .pricing import number

        actual, expected = number(response_mm), number(item["expected_value"])
        if actual is not None and expected is not None:
            mismatch = {">=": actual < expected, "<=": actual > expected}.get(
                item["operator"], actual != expected
            )
            if mismatch:
                result.update(
                    risk="红" if item["mandatory"] else "橙", note="厚度响应存在差异，请核实实际材料"
                )
    return result


def snapshot(order, analysis, findings):
    extracted = analysis.get("requirements", {})
    price = analysis.get("price", {})
    notice = analysis.get("announcement", {})
    items = extracted.get("items", [])
    pending = sum(not f["human_confirmed"] for f in findings)
    pending += sum(r["human_review_status"] == "PENDING" for r in items)
    return dict(
        schema_version="1.0",
        order_id=order["order_id"],
        project=dict(
            name=order["title"],
            number=order["project_number"],
            package_id=order["package_id"],
            procurement_method=None,
            category=order["category"],
            deadline=order["bid_deadline"],
            agency=notice.get("agency"),
            budget=notice.get("budget"),
            price_ceiling=price.get("ceiling", notice.get("price_ceiling")),
            currency="CNY",
        ),
        scope=dict(
            plan=PLANS[order["plan"]],
            bid_version=order["bid_version"],
            pages_total=extracted.get("pages_total"),
            pages_readable=extracted.get("pages_readable"),
            unreadable_pages=extracted.get("unreadable_pages", []),
            missing_files=[],
            coverage_complete=False,
            review=PENDING,
            sources=extracted.get("sources", []),
        ),
        requirements=items,
        findings=[
            dict(
                id=str(f["finding_id"]),
                rule_id=f["rule_id"],
                requirement_id=f["requirement_id"],
                status="UNKNOWN",
                risk=RISKS[f["risk_level"]],
                title=f["issue"],
                evidence=[
                    dict(
                        file_id=None, pdf_page=None, cell=f["bid_reference"], quote=f["source_reference"]
                    )
                ],
                expected=None,
                actual=None,
                impact=f["issue"],
                recommendation=f["recommendation"],
                human_review_required=True,
                human_review_status="CONFIRMED" if f["human_confirmed"] else "PENDING",
                rectification_status=f["rectification_status"],
            )
            for f in findings
        ],
        price_checks=price,
        summary={
            **{v.lower(): sum(f["risk_level"] == k for f in findings) for k, v in RISKS.items()},
            "pending_human_reviews": pending,
        },
        release=dict(
            approved=bool(order["formal_file_id"]),
            primary_reviewer=order["reviewer_id"],
            secondary_reviewer=order["checker_id"],
            released_at=order["delivered_at"],
        ),
    )
