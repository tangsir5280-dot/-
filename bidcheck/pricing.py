"""只接受明细数值，不执行公式。保留原始十进制精度。"""

import re
from decimal import ROUND_HALF_UP, Decimal, localcontext

PENDING = "待人工确认"
DIGITS = "零壹贰叁肆伍陆柒捌玖"


def number(value):
    if value in (None, ""):
        return None
    if not re.fullmatch(r"-?\d{1,18}(?:\.\d{1,12})?", str(value)):
        raise ValueError("请填写十进制数字，不含逗号或单位")
    return Decimal(str(value))


def money(value):
    return None if value is None else format(value, "f")


def uppercase(text):
    """中文人民币大写转元，无法可靠解析时交给人工。"""
    text = re.sub(r"\s+", "", text).removeprefix("人民币").replace("圆", "元")
    match = re.fullmatch(
        r"(.+?)元(?:([壹贰叁肆伍陆柒捌玖])角)?(?:零?([壹贰叁肆伍陆柒捌玖])分|[整正])?", text
    )
    if not match:
        return None
    whole, jiao, fen = match.groups()
    total = 0
    for magnitude, factor in (("亿", 10**8), ("万", 10000), ("", 1)):
        if magnitude and magnitude not in whole:
            continue
        if magnitude:
            group, whole = whole.split(magnitude, 1)
            if not group:
                return None
        else:
            group = whole
        if not group or (group == "零" and total == 0 and not magnitude):
            continue
        subtotal = 0
        previous = 10000
        while group:
            m = re.match(r"零?([壹贰叁肆伍陆柒捌玖])([仟佰拾]?)", group)
            if not m:
                return None
            unit = {"仟": 1000, "佰": 100, "拾": 10, "": 1}[m[2]]
            if unit >= previous:
                return None
            subtotal += DIGITS.index(m[1]) * unit
            previous = unit
            group = group[m.end() :]
        total += subtotal * factor
    return (
        Decimal(total)
        + Decimal(DIGITS.index(jiao or "零")) / 10
        + Decimal(DIGITS.index(fen or "零")) / 100
    )


def calculate(rows, declared_total, upper="", ceiling=None, total_cell="B4"):
    with localcontext() as ctx:
        ctx.prec = 70
        return _calculate(rows, declared_total, upper, ceiling, total_cell)


def _calculate(rows, declared_total, upper, ceiling, total_cell):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 300:
        raise ValueError("需要 1 至 300 条明细")
    total, limit = number(declared_total), number(ceiling)
    trace, issues = [], []
    exact = rounded = stated = Decimal(0)
    complete = amounts_present = True

    def flag(rule, level, cell, issue):
        issues.append(
            dict(
                rule_id=rule,
                risk_level=level,
                bid_reference=cell,
                issue=issue,
                review=PENDING,
                recommendation="核对原表、计价口径和修正依据",
            )
        )

    for i, row in enumerate(rows, 9):
        cell = row.get("cell") or f"G{i}"
        quantity, price, amount = (number(row.get(k)) for k in ("quantity", "unit_price", "amount"))
        product = diff = None
        if amount is None:
            amounts_present = False
        else:
            stated += amount
        if quantity is None or price is None:
            complete = False
            flag("041", "灰", cell, "缺数量或单价，无法复算")
        else:
            product = quantity * price
            exact += product
            rounded += product.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
            if amount is None:
                flag("041", "灰", cell, "缺填报合价")
            else:
                diff = amount - product
                if diff:
                    flag("041", "黄", cell, f"行合价差额 {money(diff)} 元")
            if price <= 0 or quantity <= 0:
                flag("047", "灰", cell, "请核实非正数")
        trace.append(
            dict(
                cell=cell,
                name=row.get("name", ""),
                quantity=money(quantity),
                unit_price=money(price),
                amount=money(amount),
                recalculated=money(product),
                difference=money(diff),
                review=PENDING,
            )
        )
    if not complete:
        exact = rounded = None
    delta = total - exact if total is not None and complete else None
    stated_delta = total - stated if total is not None and amounts_present else None
    if total is None:
        flag("042", "灰", total_cell, "缺填报总价")
    elif delta or (amounts_present and stated != total):
        flag(
            "042",
            "黄",
            total_cell,
            f"总价与明细不符，填报减复算 {money(delta) if complete else '待核'} 元，"
            f"填报减各行填报合价之和 {money(stated_delta) if amounts_present else '待核'} 元",
        )
    parsed = uppercase(upper or "")
    if parsed is None:
        flag("043", "灰", total_cell, "大写金额缺失或无法解析")
    elif total is not None and total != parsed:
        flag("043", "黄", total_cell, "大小写金额不一致，请核实报价修正风险")
    over = total > limit if limit is not None and total is not None else None
    corrected_over = exact > limit if limit is not None and complete else None
    if over or corrected_over:
        flag("038", "红", total_cell, "填报或复算金额超过最高限价")
    elif limit is None:
        flag("038", "灰", total_cell, "未提供最高限价")
    return dict(
        engine="decimal",
        calculation_status="COMPLETED" if complete else "UNKNOWN",
        declared_total=money(total),
        recalculated_total=money(exact),
        stated_sum=money(stated) if amounts_present else None,
        difference=money(delta),
        stated_difference=money(stated_delta),
        rounded_line_sum=money(rounded),
        rounded_total=money(exact.quantize(Decimal(".01"), rounding=ROUND_HALF_UP))
        if complete
        else None,
        upper=upper,
        parsed_upper=money(parsed),
        ceiling=money(limit),
        exceeds_ceiling=over,
        recalculated_exceeds_ceiling=corrected_over,
        low_price_review="UNKNOWN",
        total_cell=total_cell,
        calculation_trace=trace,
        issues=issues,
        review=PENDING,
    )


def read_sheet(body, file_id):
    """读取工具包输入格。重新计算 H/I 等派生列，禁止把缓存公式当成原始输入。"""
    from io import BytesIO
    from zipfile import BadZipFile, ZipFile

    from openpyxl import load_workbook

    try:
        with ZipFile(BytesIO(body)) as archive:
            if sum(i.file_size for i in archive.infolist()) > 64 * 1024**2:
                raise ValueError("工作簿过大")
        book = load_workbook(BytesIO(body), read_only=True, keep_links=False, data_only=False)
        try:
            sheet = book["报价复算"]
            values = list(
                sheet.iter_rows(min_row=4, max_row=308, min_col=1, max_col=7, values_only=True)
            )
        finally:
            book.close()
    except (KeyError, BadZipFile, RuntimeError, SyntaxError, OSError) as exc:
        raise ValueError("无法读取工具包的报价复算工作表") from exc
    if len(values) < 6 or values[4][4:7] != ("数量", "单价", "填报合价"):
        raise ValueError("请核对报价复算表的第 8 行表头")
    rows = []
    for i, row in enumerate(values[5:], 9):
        if any(v is not None for v in row):
            rows.append(
                dict(
                    name=str(row[1] or ""),
                    quantity=row[4],
                    unit_price=row[5],
                    amount=row[6],
                    cell=f"#{file_id} 报价复算!G{i}",
                )
            )
    return rows, values[0][1], values[1][1]
