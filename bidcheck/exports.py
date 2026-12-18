"""按订单生成独立工作簿和报告，复用 toolkit 的规则、版式和公式。"""

from decimal import Decimal
from io import BytesIO

from toolkit.scripts import checklist
from toolkit.scripts import documents as doc

from .storage import now

NOTICE = "仅提示风险，不承诺中标，不代替评审机构判断。自动检查结果均待人工确认。"


def put(sheet, row, values):
    for col, value in values.items():
        cell = sheet[f"{col}{row}"]
        cell.value = value
        if isinstance(value, str):
            cell.data_type = "s"  # 原文可能以等号开头，禁止当作公式


def workbook(order, findings, price):
    book = checklist.workbook()
    plan = checklist.PLANS[[199, 499, 999].index(order["plan"])]
    put(
        book["订单登记"],
        5,
        dict(
            A=order["order_id"],
            B=order["customer_id"],
            C=order["project_number"],
            D=order["bid_deadline"],
            E=plan,
            F="已锁定",
            G="已收款" if order["fee"] else "待收款",
            H=order["reviewer_id"],
            I=order["checker_id"],
            J=order["status"],
            K=order["package_id"],
            L=order["page_count"],
            M=order["bid_version"],
            N=order["fee"],
            O=order["delivery_deadline"],
            P=order["delivered_at"],
            Q=order["review_used"],
        ),
    )
    put(
        book["独家冲突登记"],
        5,
        dict(
            A=order["project_number"],
            D=order["customer_id"],
            F=order["purchaser"],
            G=order["title"],
            I=order["url"],
            L="人工体检",
            P=order["project_key"],
        ),
    )
    checks = book["100条规则"]
    put(checks, 2, dict(A=f"{order['title']}　{order['package_id']}　{NOTICE}"))
    for i, f in enumerate(findings, 5):
        put(
            book["整改复查"],
            i,
            dict(
                A=f["finding_id"],
                B=f["rule_id"],
                C=f["risk_level"],
                D=f["bid_reference"],
                E=f["issue"] + "\n" + f["recommendation"],
                I=f["rectification_status"],
            ),
        )
    for rule in {f["rule_id"] for f in findings}:
        matches = [f for f in findings if f["rule_id"] == rule]
        level = min((f["risk_level"] for f in matches), key="红橙黄灰".index)
        confirmed = all(f["human_confirmed"] for f in matches)

        def join(key, matches=matches):
            return "\n".join(f[key] for f in matches)

        put(
            checks,
            int(rule) + 4,
            dict(
                G="适用",
                H="未通过" if confirmed and level != "灰" else "需人工确认",
                I=join("bid_reference"),
                J=join("recommendation"),
                L=level,
                N=join("source_reference"),
                O=join("issue"),
                P=("已完成两遍复核" if order["second_review_at"] else "已人工确认")
                if confirmed else "待复核",
            ),
        )
    sheet = book["报价复算"]

    def numeric(value):
        return Decimal(value) if value is not None else None

    sheet["B4"] = numeric(price.get("declared_total"))
    sheet["B5"] = numeric(price.get("ceiling"))
    for i, row in enumerate(price.get("calculation_trace", []), 9):
        put(
            sheet,
            i,
            dict(
                A=i - 8,
                B=row["name"],
                E=numeric(row["quantity"]),
                F=numeric(row["unit_price"]),
                G=numeric(row["amount"]),
                L=row["cell"],
            ),
        )
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


def report(order, files, findings, price, reviews, formal):
    label = "正式版" if formal else "草稿 · 待人工确认"
    d = doc.start("投标文件体检报告", label + "   仅限委托方使用")

    def line(text):
        doc.para(d, text)

    line(f"{order['title']}　｜　{label}")
    line(f"{order['customer_id']}　{order['order_id']}　{now()[:10]}")
    line(
        f"套餐 {order['plan']} 元　审核版本 {order['bid_version'] or '待核'}　审核人 {order['reviewer_id'] or '待定'}"
    )
    line(
        f"单人两遍复核　首次确认 {order['first_review_at'] or '待确认'}　"
        f"第二遍确认 {order['second_review_at'] or '待确认'}"
    )
    line(NOTICE)
    doc.heading(d, "01　项目概况")
    doc.table(
        d,
        ["项目", "以最终有效文件为准"],
        [
            [n, order[k] or "待核"]
            for n, k in [
                ("项目编号", "project_number"),
                ("采购人", "purchaser"),
                ("采购包", "package_id"),
                ("递交截止", "bid_deadline"),
                ("公告", "url"),
            ]
        ],
        [24, 76],
    )
    doc.heading(d, "02　审核资料及范围")
    line("仅覆盖本单已核对的材料和下列问题。缺失附件、图片、外部状态和材料真实性须另行核实。")
    doc.table(
        d,
        ["文件类别", "文件名", "版本"],
        [[f["category"], f["filename"], str(f["version"])] for f in files if f["category"] != "报告"],
        [25, 60, 15],
    )
    doc.heading(d, "03　风险总览")
    line("　".join(f"{key}色 {sum(f['risk_level'] == key for f in findings)} 项" for key in doc.TINT))
    line("优先核实红色风险与强制条款。灰色表示资料不足或状态未知。")
    for i, key in enumerate(doc.TINT, 4):
        doc.heading(d, f"0{i}　{key}色" + ("待确认事项" if key == "灰" else "风险明细"), page=i == 4)
        selected = [f for f in findings if f["risk_level"] == key]
        if not selected:
            line("暂无登记")
        for f in selected:
            doc.table(
                d,
                ["等级", "问题 / 规则", "采购依据", "投标位置", "差异及影响"],
                [
                    [
                        key,
                        f"{f['finding_id']} / {f['rule_id']}",
                        f["source_reference"] or "待核",
                        f["bid_reference"] or "待核",
                        f["issue"],
                    ]
                ],
                [10, 18, 25, 19, 28],
            )
            line(
                f"整改建议　{f['recommendation'] or '待补充'}　　复核　{f['confirmed_by'] or '待人工确认'}"
            )
    doc.heading(d, "08　报价复算表", page=True)
    if price:
        line("金额单位为元，按原始乘积合计。自动结果待人工确认，另核税费和舍入规则。")
        doc.table(
            d,
            ["位置", "数量", "单价", "填报合价", "复算合价", "差额"],
            [
                [
                    r[k] or "待核"
                    for k in ("cell", "quantity", "unit_price", "amount", "recalculated", "difference")
                ]
                for r in price["calculation_trace"]
            ],
            [20, 12, 17, 17, 17, 17],
        )
        for title, key in [
            ("最高限价", "ceiling"),
            ("填报", "declared_total"),
            ("大写", "upper"),
            ("复算合计", "recalculated_total"),
            ("填报减复算", "difference"),
        ]:
            line(title + "　" + (price[key] or "待核"))
    else:
        line("未登记报价复算")
    doc.heading(d, "09　客户整改任务单")
    doc.table(
        d,
        ["问题", "整改任务及评分补充材料", "状态"],
        [[str(f["finding_id"]), f["recommendation"], f["rectification_status"]] for f in findings],
        [14, 63, 23],
    )
    line("修改后请附对应问题编号、整改版本和修改说明。")
    doc.heading(d, "10　最终递交前确认")
    line("□ 最新更正　□ 资格及授权　□ 保证金　□ 报价一致性　□ 签章及加密　□ 上传与回执")
    doc.heading(d, "11　复查结果")
    line(f"已使用 {order['review_used']} / {order['review_quota']} 次复查")
    for r in reviews:
        line(
            f"第 {r['round']} 次　文件 #{r['file_id']}　{r['reviewed_at']}　{r['reviewer']}　{r['conclusion']}"
        )
    doc.heading(d, "12　免责声明")
    line("本报告仅依据所提供材料给出检查和整改建议。" + NOTICE + "最终报价、签署和递交由委托方负责。")
    buf = BytesIO()
    d.save(buf)
    return buf.getvalue()


class Exports:
    def check_release(self, data=None):
        data = data or self.detail()
        if not data["snapshot"]["scope"]["sources"]:
            raise ValueError("请重新提取并核对最新招标文件")
        if any(
            (f["risk_level"] == "红" or f["mandatory"] or f["rule_id"] == "008")
            and not f["human_confirmed"]
            for f in data["findings"]
        ):
            raise ValueError("红色、强制问题或规则 008 待人工确认")
        if any(
            r["mandatory"] and r["human_review_status"] != "CONFIRMED"
            for r in data["snapshot"]["requirements"]
        ):
            raise ValueError("强制条款待人工确认")

    def export(self, kind):
        self.require("AI处理中", "人工审核中", "单人两遍复核中", "已交付", "待客户整改", "复查中", "已完成")
        data = self.detail()
        price = data["snapshot"]["price_checks"]
        findings = data["findings"]
        if kind == "xlsx":
            body = workbook(self.order, findings, price)
            name = "投标体检检查表.xlsx"
        elif kind in ("draft", "formal"):
            formal = kind == "formal"
            if formal:
                self.check_release(data)
                self.require("单人两遍复核中", "复查中", "已完成")
                if not self.order["second_review_at"]:
                    raise ValueError("请单独确认第二遍复核")
            body = report(self.order, data["files"], findings, price, data["reviews"], formal)
            name = "投标体检报告" + ("正式版" if formal else "草稿") + ".docx"
        else:
            raise ValueError("导出类型无效")
        file = self.save("报告", name, body)
        if kind == "formal":
            self.update(formal_file_id=file["file_id"])
        return file
