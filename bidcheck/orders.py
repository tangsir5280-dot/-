"""预约、独家冲突、线下收款与人工工作流。"""

import re
import unicodedata
from datetime import datetime, timedelta
from uuid import uuid4

from .pricing import money, number
from .storage import now

# 套餐 -> 页数、复查次数、初审工作日
PLANS = {199: (80, 0, 1), 499: (200, 1, 1), 999: (400, 2, 2)}
FLOW = "草稿 独家冲突检查 检查通过 待付款 待资料 待初审 AI处理中 人工审核中 双人复核中 已交付 待客户整改 复查中 已完成 按约删除资料".split()


class Conflict(ValueError):
    pass


def normalize(value):
    s = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\s()\[\]【】〔〕{}「」]", "", s)


def project_key(project_number, purchaser, title):
    code = normalize(project_number)
    if code:
        return "no:" + code
    buyer, name = normalize(purchaser), normalize(title)
    if not buyer or not name:
        raise ValueError("无编号时需填写采购人和项目名称")
    return f"name:{len(buyer)}:{buyer}{name}"


def parse_number(text):
    text = unicodedata.normalize("NFKC", text)
    m = re.search(
        r"(?:项目|采购|招标|公告)(?:编号|号)\s*[:：]?\s*([A-Za-z0-9\[\]【】()〔〕_./-]*\d[A-Za-z0-9_./-]*)",
        text,
    )
    if not m:
        # 仅接受明确带字母前缀及数字段的独立编号，日期和金额不作编号。
        m = re.search(r"(?<![A-Za-z0-9])([A-Za-z]{2,12}-[0-9]{3,}(?:-[A-Za-z0-9]+)*)", text)
    return m[1].rstrip(".") if m else ""


def due(start, days):
    while days:
        start += timedelta(days=1)
        if start.weekday() < 5:
            days -= 1
    return start.isoformat(timespec="seconds")


class Orders:
    def prefill(self, project_id, announcement=""):
        t = self.one("SELECT * FROM tenders WHERE id=?", project_id)
        title = t["title"] or ""
        return dict(
            project_id=t["id"],
            title=title,
            purchaser=t["buyer"] or "",
            region=t["region"] or "",
            bid_deadline=t["deadline"] or "",
            url=t["url"] or "",
            category=t["category"],
            project_number=parse_number(announcement) or parse_number(title),
        )

    def draft(
        self,
        project_id,
        customer_id,
        plan=499,
        project_number=None,
        purchaser=None,
        title=None,
        package_id="",
        page_count=0,
        bid_deadline=None,
        region=None,
        url=None,
        announcement="",
        delete_after=None,
    ):
        project = self.prefill(project_id, announcement)
        for field, value in dict(
            project_number=project_number,
            purchaser=purchaser,
            title=title,
            bid_deadline=bid_deadline,
            region=region,
            url=url,
        ).items():
            if value is not None:
                project[field] = value.strip()
        plan, page_count = int(plan), int(page_count)
        if plan not in PLANS or not 0 <= page_count <= PLANS[plan][0] or not customer_id.strip():
            raise ValueError("请核实套餐、页数和客户")
        if delete_after:
            delete_after = (
                datetime.fromisoformat(delete_after).astimezone().isoformat(timespec="seconds")
            )
        key = project_key(project["project_number"], project["purchaser"], project["title"])
        self.oid = uuid4().hex
        self.insert(
            "audit_order",
            dict(
                **project,
                order_id=self.oid,
                project_key=key,
                customer_id=customer_id.strip(),
                package_id=package_id,
                plan=plan,
                page_count=page_count,
                status="草稿",
                created_at=now(),
                review_quota=PLANS[plan][1],
                delete_after=delete_after,
            ),
        )
        self.order = self.get_order()
        self.log("预约草稿", None, self.order)
        return self.order

    def acquire(self, project, service):
        key = project_key(project["project_number"], project["purchaser"], project["title"])
        # 同一标讯手补编号时，仍与按采购人和标题锁定的写标服务互斥。
        if self.rows(
            """SELECT 1 FROM project_exclusivity
                        WHERE (project_key=? OR project_id=?) AND released_at IS NULL""",
            key,
            project["project_id"],
        ):
            raise Conflict("项目已被锁定，请人工核对独家记录")
        lock = {k: project[k] for k in ("project_id", "project_number", "purchaser", "customer_id")}
        lock.update(
            project_key=key,
            service_type=service,
            order_id=self.oid,
            status="锁定",
            locked_at=now(),
            reviewed_by=self.actor,
        )
        lock["lock_id"] = self.insert("project_exclusivity", lock)
        self.log("独家锁定", None, lock)
        return lock

    def bid(self, project_id, customer_id, project_number=None):
        project = self.prefill(project_id)
        if not customer_id.strip():
            raise ValueError("需先登记实际投标客户")
        if project_number:
            project["project_number"] = project_number
        return self.acquire(dict(**project, customer_id=customer_id), "写标书")

    def release(self, lock_id, reason):
        if not reason.strip():
            raise ValueError("请填写释放原因")
        lock = self.one(
            "SELECT * FROM project_exclusivity WHERE lock_id=? AND released_at IS NULL", lock_id
        )
        self.oid = lock["order_id"]
        self.db.execute(
            """UPDATE project_exclusivity SET status='已释放', released_at=?,
                         released_by=?,reason=? WHERE lock_id=?""",
            (now(), self.actor, reason, lock_id),
        )
        released = self.one("SELECT * FROM project_exclusivity WHERE lock_id=?", lock_id)
        self.log("人工释放", lock, released)
        return released

    def check(self):
        self.require("草稿")
        self.update(status="独家冲突检查")
        try:
            self.acquire(self.order, "体检")
        except Conflict:
            self.update(status="冲突拒单")
        else:
            self.update(status="检查通过")
        return self.order

    def pay(self, amount, method, paid_at=None):
        self.require("待付款")
        fee = number(amount)
        if not method.strip() or fee is None or fee <= 0 or fee.as_tuple().exponent < -2:
            raise ValueError("请填写收款方式及有效实付金额（元）")
        stamp = (
            datetime.fromisoformat(paid_at).astimezone().isoformat(timespec="seconds")
            if paid_at
            else now()
        )
        self.update(status="待资料", fee=money(fee), payment_method=method, paid_at=stamp)
        return self.order

    def advance(self, status, waiver="", delivery_deadline=None):
        allowed = {
            "检查通过": "待付款",
            "待资料": "待初审",
            "待初审": "AI处理中",
            "AI处理中": "人工审核中",
            "人工审核中": "双人复核中",
            "双人复核中": "已交付",
            "已交付": "待客户整改",
            "待客户整改": "复查中",
            "复查中": "已完成",
        }
        if allowed.get(self.order["status"]) != status or not status:
            raise ValueError("禁止跳转，请按顺序完成独家检查、收款、审核和交付")
        self.require(self.order["status"])
        changes = {}
        if status == "待初审":
            if not self.order["bid_version"] or not self.rows(
                "SELECT 1 FROM audit_file WHERE order_id=? AND category='招标文件'", self.oid
            ):
                raise ValueError("请先收齐招标文件和投标文件")
            deadline = due(datetime.now().astimezone(), PLANS[self.order["plan"]][2])
            if delivery_deadline:
                deadline = (
                    datetime.fromisoformat(delivery_deadline).astimezone().isoformat(timespec="seconds")
                )
            changes["delivery_deadline"] = deadline
        elif status == "人工审核中":
            if "requirements" not in self.analysis():
                self.extract()
            changes["reviewer_id"] = self.actor
        elif status == "双人复核中":
            changes["checker_id"] = self.actor
        elif status == "已交付":
            if not self.order["formal_file_id"]:
                raise ValueError("请先人工复核并生成正式报告")
            self.read(self.file(self.order["formal_file_id"]))
            changes["delivered_at"] = now()
        elif status == "已完成":
            if self.rows(
                """SELECT 1 FROM audit_file f WHERE order_id=? AND category='整改版'
                          AND NOT EXISTS(SELECT 1 FROM audit_review r WHERE r.file_id=f.file_id)""",
                self.oid,
            ):
                raise ValueError("仍有整改版未登记复查结论")
            if self.order["review_used"] < self.order["review_quota"]:
                if not waiver.strip():
                    raise ValueError("还有复查额度，请登记放弃原因或继续复查")
                self.log("放弃剩余复查", None, waiver)
        self.update(status=status, **changes)
        return self.order

    def quota(self):
        if self.order["review_used"] >= self.order["review_quota"]:
            raise ValueError("复查额度已用完")

    def review(self, file_id, conclusion):
        self.require("复查中")
        self.quota()
        file = self.file(file_id)
        if (
            not conclusion.strip()
            or file["category"] != "整改版"
            or self.rows("SELECT 1 FROM audit_review WHERE file_id=?", file_id)
        ):
            raise ValueError("请选择未复查的整改版并填写结论")
        record = dict(
            order_id=self.oid,
            round=self.order["review_used"] + 1,
            file_id=file_id,
            conclusion=conclusion,
            reviewer=self.actor,
            reviewed_at=now(),
        )
        self.insert("audit_review", record)
        self.update(review_used=record["round"])
        self.log("登记复查", None, record)
        return record
