import json

from toolkit.scripts import checklist

from . import extract, pricing
from .storage import now

RULES = {row[0]: row for row in checklist.rules()}


class Checks:
    def analysis(self):
        return {
            r["kind"]: json.loads(r["result"])
            for r in self.rows("SELECT * FROM audit_analysis WHERE order_id=?", self.oid)
        }

    def findings(self):
        return self.rows("SELECT * FROM audit_finding WHERE order_id=? ORDER BY finding_id", self.oid)

    def snapshot(self):
        return extract.snapshot(self.order, self.analysis(), self.findings())

    def invalidate(self):
        if self.order["status"] == "单人两遍复核中":
            self.update(
                status="人工审核中", first_review_at=None, second_review_at=None,
                checker_id=None, formal_file_id=None,
            )

    def editing(self):
        self.require("AI处理中", "人工审核中", "单人两遍复核中")
        self.invalidate()

    def clear_analysis(self, kind):
        old = self.analysis().get(kind)
        if old is not None:
            self.db.execute("DELETE FROM audit_analysis WHERE order_id=? AND kind=?", (self.oid, kind))
            self.log("清除过期结果", {kind: old}, None)
            for f in self.findings():
                if f["origin"] == kind:
                    self.remove(f["finding_id"])

    def store_analysis(self, kind, value):
        prior = self.analysis().get(kind)
        self.db.execute(
            "INSERT OR REPLACE INTO audit_analysis VALUES(?,?,?)",
            (self.oid, kind, json.dumps(value, ensure_ascii=False)),
        )
        if prior is None:
            self.log("生成候选", None, {kind: value})

    def extract(self):
        self.editing()
        files = self.rows(
            """SELECT * FROM audit_file WHERE order_id=? AND category='招标文件'
                         ORDER BY version""",
            self.oid,
        )
        latest = {f["filename"]: f for f in files}
        if not latest:
            raise ValueError("未收到招标文件")
        self.clear_analysis("requirements")
        items, sources, unreadable = [], [], []
        pages_total = pages_readable = 0
        for f in latest.values():
            name = f["filename"]
            body = self.read(f)
            try:
                pages, is_pdf, images = extract.read_document(name, body)
            except ValueError:
                # 不可读附件不能掩盖其他文件的强制项。
                sources.append(
                    dict(
                        file_id=f["file_id"],
                        filename=name,
                        version=f["version"],
                        readable=False,
                        review=pricing.PENDING,
                    )
                )
                self.add(
                    "008",
                    "灰",
                    "文件不可读，需人工核对原件及全部强制条款",
                    source_reference=name,
                    origin="requirements",
                    mandatory=True,
                )
                continue
            bad = [n for n, p in enumerate(pages, 1) if not p.strip() or "�" in p]
            if is_pdf:
                unreadable.extend(bad)
                pages_total += len(pages)
                pages_readable += len(pages) - len(bad)
            sources.append(
                dict(
                    file_id=f["file_id"],
                    filename=name,
                    version=f["version"],
                    unreadable_pages=bad if is_pdf else [],
                    review=pricing.PENDING,
                )
            )
            candidates = extract.extract_requirements(pages, f["file_id"], is_pdf)
            items.extend(candidates)
            if bad or images or not candidates:
                self.add(
                    "008",
                    "灰",
                    "图片、空页或未识别条款，需人工核对",
                    source_reference=name,
                    origin="requirements",
                    recommendation="核实原件、缺页及附件",
                )
        self.store_analysis(
            "requirements",
            dict(
                items=items,
                sources=sources,
                pages_total=pages_total or None,
                pages_readable=pages_readable if pages_total else None,
                unreadable_pages=unreadable,
            ),
        )
        return self.snapshot()

    def requirement(
        self, requirement_id, superseded=False, response_mm=None, commitment_covers=False, legible=True
    ):
        self.editing()
        data = self.analysis().get("requirements", {})
        item = next((r for r in data.get("items", []) if r["id"] == requirement_id), None)
        if not item or not all(type(b) is bool for b in (superseded, commitment_covers, legible)):
            raise ValueError("请核实条款和复核选项")
        before = item.copy()
        item.update(
            superseded=superseded,
            human_review_status="CONFIRMED",
            review="已人工确认",
            reviewer=self.actor,
            reviewed_at=now(),
            response_mm=response_mm,
            commitment_covers=commitment_covers,
            legible=legible,
        )
        suggestion = extract.compare(
            item, response_mm=response_mm, commitment_covers=commitment_covers, legible=legible
        )
        item["comparison"] = suggestion
        # 核实条款本身不能隐式消除原先的风险，须单独确认或删除。
        reference = f"{response_mm} mm" if response_mm else ""
        if suggestion["risk"] and not any(
            f["requirement_id"] == requirement_id
            and f["issue"] == suggestion["note"]
            and f["bid_reference"] == reference
            for f in self.findings()
        ):
            self.add(
                "053" if legible else "008",
                suggestion["risk"],
                suggestion["note"],
                source_reference=item["source"]["quote"],
                requirement_id=requirement_id,
                mandatory=item["mandatory"],
                origin="requirements",
                bid_reference=reference,
            )
        self.store_analysis("requirements", data)
        self.log("复核条款", before, item)
        return item

    def price_sheet(self, file_id, upper=""):
        self.require("AI处理中", "人工审核中", "单人两遍复核中")
        f = self.file(file_id)
        if f["category"] != "投标文件" or not f["filename"].lower().endswith(".xlsx"):
            raise ValueError("仅支持本单投标文件中的工具包 xlsx")
        rows, total, limit = pricing.read_sheet(self.read(f), f["file_id"])
        return self.price(rows, total, upper, limit, total_cell=f"#{file_id} 报价复算!B4")

    def price(self, rows, declared_total, upper="", ceiling=None, total_cell="B4"):
        self.editing()
        result = pricing.calculate(rows, declared_total, upper, ceiling, total_cell)
        self.clear_analysis("price")
        self.store_analysis("price", result)
        for issue in result["issues"]:
            self.add(origin="price", **{k: v for k, v in issue.items() if k != "review"})
        return result

    def add(
        self,
        rule_id,
        risk_level,
        issue,
        requirement_id="",
        source_reference="",
        bid_reference="",
        recommendation="",
        mandatory=False,
        rectification_status="待确认",
        origin="manual",
    ):
        if (
            rule_id not in RULES
            or risk_level not in checklist.RISK
            or not issue.strip()
            or type(mandatory) is not bool
        ):
            raise ValueError("请核对规则编号、风险等级及问题说明")
        f = dict(
            order_id=self.oid,
            rule_id=rule_id,
            risk_level=risk_level,
            issue=issue,
            requirement_id=requirement_id,
            source_reference=source_reference,
            bid_reference=bid_reference,
            recommendation=recommendation,
            mandatory=mandatory,
            rectification_status=rectification_status,
            origin=origin,
        )
        fid = self.insert("audit_finding", f)
        result = self.get_finding(fid)
        self.log("新增问题", None, result)
        return result

    def get_finding(self, finding_id):
        return self.one(
            "SELECT * FROM audit_finding WHERE order_id=? AND finding_id=?", self.oid, finding_id
        )

    def finding(self, finding_id=None, **fields):
        self.editing()
        allowed = {
            "rule_id",
            "risk_level",
            "issue",
            "requirement_id",
            "source_reference",
            "bid_reference",
            "recommendation",
            "mandatory",
            "rectification_status",
        }
        if not fields or fields.keys() - allowed:
            raise ValueError("无效的问题字段")
        if finding_id is None:
            return self.add(**fields)
        old = self.get_finding(finding_id)
        if (
            old["rule_id"] == "008"
            and fields.get("rule_id", "008") != "008"
            and not old["human_confirmed"]
        ):
            raise ValueError("修改规则前请先人工确认 008")
        f = {**old, **fields}
        if (
            f["rule_id"] not in RULES
            or f["risk_level"] not in checklist.RISK
            or not f["issue"].strip()
            or ("mandatory" in fields and type(fields["mandatory"]) is not bool)
        ):
            raise ValueError("问题信息无效")
        self.change_finding(old, **fields, origin="manual", human_confirmed=0, confirmed_by=None)
        return self.get_finding(finding_id)

    def change_finding(self, old, **changes):
        keys = ",".join(f"{k}=?" for k in changes)
        self.db.execute(
            f"UPDATE audit_finding SET {keys} WHERE finding_id=?", (*changes.values(), old["finding_id"])
        )
        self.log("更新问题", old, {**old, **changes})

    def reset_confirmations(self):
        for f in self.findings():
            if f["human_confirmed"]:
                self.change_finding(f, human_confirmed=0, confirmed_by=None)

    def confirm(self, finding_id):
        self.require("人工审核中", "单人两遍复核中")
        self.invalidate()
        old = self.get_finding(finding_id)
        self.change_finding(old, human_confirmed=1, confirmed_by=self.actor)
        return self.get_finding(finding_id)

    def remove(self, finding_id):
        old = self.get_finding(finding_id)
        self.db.execute("DELETE FROM audit_finding WHERE finding_id=?", (old["finding_id"],))
        self.log("删除问题", old, None)
        return {"removed": finding_id}

    def delete_finding(self, finding_id):
        self.editing()
        old = self.get_finding(finding_id)
        if old["rule_id"] == "008" and not old["human_confirmed"]:
            raise ValueError("删除前请先人工确认 008")
        return self.remove(finding_id)
