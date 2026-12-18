"""预约、独家冲突、线下收款与人工工作流。"""

import re
import unicodedata
from datetime import datetime, timedelta
from uuid import uuid4

from .announcement import fold_separators, parse_announcement, parse_number
from .pricing import money, number
from .storage import local_announcement, now

# 套餐 -> 页数、复查次数、初审工作日
PLANS = {199: (80, 0, 1), 499: (200, 1, 1), 999: (400, 2, 2)}
FLOW = "草稿 独家冲突检查 检查通过 待付款 待资料 待初审 AI处理中 人工审核中 单人两遍复核中 已交付 待客户整改 复查中 已完成 按约删除资料".split()


def review_time():
    return datetime.now().astimezone()


class Conflict(ValueError):
    def __init__(self, message, *, lock_id=None):
        super().__init__(message)
        self.details = {"reason": message, "lock_id": lock_id}


def normalize(value):
    s = fold_separators(unicodedata.normalize("NFKC", value)).casefold()
    s = re.sub(r"[\s()\[\]【】〔〕{}「」-]+", "-", s)
    # 数字段之间保留一个边界，避免 001-1 与 0011 相撞。
    return re.sub(r"(?<!\d)-|-(?!\d)", "", s)


def project_key(project_number, purchaser, title):
    code = normalize(project_number)
    if code:
        return "no:" + code
    buyer, name = normalize(purchaser), normalize(title)
    if not buyer or not name:
        raise ValueError("无编号时需填写采购人和项目名称")
    return f"name:{len(buyer)}:{buyer}{name}"


def canonical_key(key):
    """按旧锁保存的采购人长度拆分。无法还原的键返回 None，交由人工核对。"""
    if not isinstance(key, str):
        return None
    if key.startswith("no:"):
        code = normalize(key[3:])
        return "no:" + code if code else None
    try:
        kind, size, value = key.split(":", 2)
        if kind != "name" or not re.fullmatch(r"[1-9][0-9]*", size):
            return None
        boundary = int(size)
        return project_key("", value[:boundary], value[boundary:])
    except ValueError:
        return None


def due(start, days):
    while days:
        start += timedelta(days=1)
        if start.weekday() < 5:
            days -= 1
    return start.isoformat(timespec="seconds")


class Orders:
    def prefill(self, project_id, announcement=None):
        t = self.one("SELECT * FROM tenders WHERE id=?", project_id)
        if announcement is None:
            announcement = local_announcement(self.root, t["id"])
        parsed = parse_announcement(announcement)
        stored = self.db.execute(
            "SELECT project_number FROM ggzy_project_number WHERE tender_id=?", (t["id"],)
        ).fetchone()
        project = dict(
            project_id=t["id"],
            title=t["title"] or "",
            purchaser=t["buyer"] or "",
            region=t["region"] or "",
            bid_deadline=t["deadline"] or "",
            url=t["url"] or "",
            category=t["category"] or "",
            project_number=stored[0] if stored else parse_number(t["title"] or ""),
        )
        for field, value in parsed.items():
            project[field] = value or project.get(field, "")
        project["sources"] = {
            k: "公告原文" if parsed.get(k) else "标讯库" if v else "空"
            for k, v in project.items()
        }
        return project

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
        announcement=None,
        agency=None,
        budget=None,
        price_ceiling=None,
        category=None,
        delete_after=None,
    ):
        project = self.prefill(project_id, announcement)
        project.pop("sources")
        project.pop("ceiling_reference")
        extra = {}
        for field, value in dict(agency=agency, budget=budget, price_ceiling=price_ceiling).items():
            original = project.pop(field)
            value = original if value is None else value.strip()
            if value:
                if field != "agency" and number(value) < 0:
                    raise ValueError("金额不能为负数")
                extra[field] = value
        for field, value in dict(
            category=category,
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
        if extra:
            self.store_analysis("announcement", extra)
        self.log("预约草稿", None, self.order)
        return self.order

    def acquire(self, project, service):
        key = project_key(project["project_number"], project["purchaser"], project["title"])
        # 同一标讯手补编号时，仍与按采购人和标题锁定的写标服务互斥。
        # 旧版有效锁可能有多个不同的旧键映射到同一新键，逐一核对，保留各自释放记录。
        active = self.db.execute(
            "SELECT lock_id, project_key, project_id FROM project_exclusivity WHERE released_at IS NULL"
        )
        for lock_id, old, pid in active:
            existing = canonical_key(old)
            if existing is None:
                raise Conflict("旧锁键无法规范化，请人工核对独家记录", lock_id=lock_id)
            if pid == str(project["project_id"]) or existing == key:
                raise Conflict("项目已被锁定，请人工核对独家记录", lock_id=lock_id)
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

    def bid(self, project_id, customer_id, project_number=None, start=None):
        project = self.prefill(project_id)
        if not customer_id.strip():
            raise ValueError("需先登记实际投标客户")
        if project_number:
            project["project_number"] = project_number
        lock = self.acquire(dict(**project, customer_id=customer_id), "写标书")
        if start is not None:
            # 回调与独家锁共用 call 的事务。启动失败由 call 统一回滚。
            if start(self.db) is False:
                raise ValueError("写标校验未通过")
        return lock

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
        key = project_key(self.order["project_number"], self.order["purchaser"], self.order["title"])
        self.update(status="独家冲突检查", project_key=key)
        try:
            self.acquire(self.order, "体检")
        except Conflict as exc:
            self.log("独家冲突", None, exc.details)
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
            "人工审核中": "单人两遍复核中",
            "单人两遍复核中": "已交付",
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
        elif status == "单人两遍复核中":
            self.check_release()
            changes["first_review_at"] = review_time().isoformat()
        elif status == "已交付":
            if not self.order["second_review_at"] or not self.order["formal_file_id"]:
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

    def second_review(self):
        self.require("单人两遍复核中")
        if self.order["second_review_at"]:
            raise ValueError("已确认第二遍复核")
        stamp = review_time()
        if stamp - datetime.fromisoformat(self.order["first_review_at"]) < timedelta(seconds=60):
            raise ValueError("首次审核后请至少间隔 60 秒再确认第二遍复核")
        self.check_release()
        self.update(checker_id=self.actor, second_review_at=stamp.isoformat())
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
