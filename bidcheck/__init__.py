"""标讯雷达投标体检。每次 call 独占一个短生命周期的 SQLite 连接。"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from . import limits
from .ggzy import ensure_numbers
from .checks import RULES, Checks
from .exports import Exports
from .orders import FLOW, PLANS, Conflict, Orders, project_key
from .storage import Files, now

__all__ = ["init", "call", "Conflict", "project_key"]

GLOBAL = {"prefill", "draft", "bid", "release", "index"}
SCOPED = {
    "detail",
    "check",
    "advance",
    "pay",
    "review",
    "second_review",
    "download",
    "upload",
    "purge",
    "finding",
    "confirm",
    "delete_finding",
    "extract",
    "requirement",
    "price",
    "price_sheet",
    "export",
    "snapshot",
}


def init(db):
    with closing(sqlite3.connect(db, timeout=30)) as con:
        con.executescript(Path(__file__).with_name("schema.sql").read_text("utf8"))
        con.execute("BEGIN IMMEDIATE")
        ensure_numbers(con)
        if "first_review_at" not in {r[1] for r in con.execute("PRAGMA table_info(audit_order)")}:
            con.execute("ALTER TABLE audit_order ADD COLUMN first_review_at TEXT")
            con.execute("ALTER TABLE audit_order ADD COLUMN second_review_at TEXT")
            # 旧版待复核订单没有独立确认记录，退回初审，保留历史归档。
            con.execute("""UPDATE audit_order SET status='人工审核中', checker_id=NULL,
                           formal_file_id=NULL WHERE status LIKE '%复核中'""")
        con.commit()


def call(db, action, *, actor="审核人", order_id=None, **params):
    if action not in GLOBAL | SCOPED or (action in SCOPED) != bool(order_id):
        raise ValueError("请核对操作及订单号")
    if not isinstance(actor, str) or not actor.strip():
        raise ValueError("请填写审核人")
    with closing(sqlite3.connect(db, timeout=30)) as con:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        session = Session(con, Path(db).resolve().parent, actor, order_id)
        con.execute("BEGIN IMMEDIATE")
        try:
            if order_id:
                session.order = session.get_order()
            result = getattr(session, action)(**params)
            if not session.logged:
                scope = {"order_id": order_id, "project_id": params.get("project_id")}
                session.log(action, scope, scope)
            con.commit()
            return result
        except Exception as error:
            con.rollback()
            for path in session.created:
                path.unlink(missing_ok=True)
            details = {"error": type(error).__name__}
            if isinstance(error, Conflict):
                details.update(error.details)
            session.log(action + " 失败", None, details)
            con.commit()
            raise


class Session(Orders, Files, Checks, Exports):
    def __init__(self, db, root, actor, oid):
        self.db, self.root, self.actor, self.oid = db, root, actor, oid
        self.created = []
        self.logged = False

    def rows(self, sql, *args):
        return [dict(r) for r in self.db.execute(sql, args)]

    def one(self, sql, *args):
        row = self.db.execute(sql, args).fetchone()
        if not row:
            raise ValueError("记录不存在或不属于本订单")
        return dict(row)

    def insert(self, table, values):
        fields = ",".join(values)
        placeholders = ",".join("?" for _ in values)
        return self.db.execute(
            f"INSERT INTO {table} ({fields}) VALUES ({placeholders})", tuple(values.values())
        ).lastrowid

    def log(self, action, before, after):
        self.logged = True
        self.insert(
            "audit_log",
            dict(
                order_id=self.oid,
                actor=self.actor,
                ts=now(),
                action=action,
                before_value=json.dumps(before, ensure_ascii=False),
                after_value=json.dumps(after, ensure_ascii=False),
            ),
        )

    def get_order(self):
        return self.one("SELECT * FROM audit_order WHERE order_id=?", self.oid)

    def update(self, **changes):
        keys = ",".join(f"{k}=?" for k in changes)
        self.db.execute(f"UPDATE audit_order SET {keys} WHERE order_id=?", (*changes.values(), self.oid))
        old = self.order
        self.order = self.get_order()
        self.log("更新订单", {k: old[k] for k in changes}, changes)

    def require(self, *states):
        status = self.order["status"]
        if status not in states:
            raise ValueError("当前状态不允许此操作：" + status)
        if status in ("人工审核中", "单人两遍复核中") and self.actor != self.order["reviewer_id"]:
            raise ValueError("请由首次审核人完成单人两遍复核")
        if status not in ("草稿", "已完成") and not self.rows(
            "SELECT 1 FROM project_exclusivity WHERE order_id=? AND released_at IS NULL", self.oid
        ):
            raise Conflict("订单独家锁已释放，禁止继续服务")

    def index(self):
        return dict(
            orders=self.rows("SELECT * FROM audit_order ORDER BY rowid DESC"),
            locks=self.rows("SELECT * FROM project_exclusivity WHERE released_at IS NULL"),
            rules=list(RULES.values()),
            flow=FLOW,
            max_upload_bytes=limits.MAX_UPLOAD,
            plans=PLANS,
        )

    def detail(self):
        return dict(
            order=self.order,
            files=self.rows("SELECT * FROM audit_file WHERE order_id=?", self.oid),
            findings=self.findings(),
            snapshot=self.snapshot(),
            reviews=self.rows("SELECT * FROM audit_review WHERE order_id=? ORDER BY round", self.oid),
        )


def purge_due(db, actor="审核人"):
    """只处理已完成且设有到期时间的订单，未完成订单交给审核人。"""
    with closing(sqlite3.connect(db)) as con:
        ids = con.execute("""SELECT order_id FROM audit_order WHERE status='已完成'
                         AND datetime(delete_after)<=datetime('now')""").fetchall()
    return [call(db, "purge", actor=actor, order_id=oid) for (oid,) in ids]
