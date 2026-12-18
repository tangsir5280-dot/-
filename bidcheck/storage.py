"""目录和文件名均由服务端生成，原名仅用作元数据。"""

import hashlib
import re
import stat
from datetime import datetime
from pathlib import PureWindowsPath

from . import limits

CATEGORIES = ("招标文件", "投标文件", "整改版", "报告")


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def validate(category, filename):
    if (
        category not in CATEGORIES
        or not filename.strip()
        or filename in (".", "..")
        or re.search(r"[/\\:\x00-\x1f]", filename)
        or PureWindowsPath(filename).drive
        or len(filename.encode()) > 255
    ):
        raise ValueError("非法文件名或分类")


def validate_size(body):
    if not body or memoryview(body).nbytes > limits.MAX_UPLOAD:
        raise ValueError(f"文件为空或超过 {limits.MAX_UPLOAD} 字节")


def reject_link(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("不允许符号链接、目录联接或重解析点")


def path_for(root, file, create=False):
    validate(file["category"], file["filename"])
    if not re.fullmatch("[a-f0-9]{32}", file["order_id"]):
        raise ValueError("非法订单号")
    folder = root
    for part in ("audit", file["order_id"], file["category"]):
        folder = folder / part
        reject_link(folder)
        if create:
            folder.mkdir(exist_ok=True, mode=0o700)
        if not folder.is_dir():
            raise ValueError("不安全的订单目录")
    path = folder / f"{int(file['version']):06d}.bin"
    reject_link(path)
    return path


class Files:
    def save(self, category, filename, body):
        validate_size(body)
        version = self.db.execute(
            "SELECT COALESCE(MAX(version),0)+1 FROM audit_file WHERE order_id=? AND category=?",
            (self.oid, category),
        ).fetchone()[0]
        file = dict(
            order_id=self.oid,
            category=category,
            filename=filename,
            version=version,
            sha256=hashlib.sha256(body).hexdigest(),
            uploaded_at=now(),
        )
        path = path_for(self.root, file, True)
        with path.open("xb") as handle:
            self.created.append(path)
            handle.write(body)
        file["file_id"] = self.insert("audit_file", file)
        self.log("保存文件", None, file)
        return file

    def file(self, file_id):
        return self.one(
            "SELECT * FROM audit_file WHERE order_id=? AND file_id=? AND deleted_at IS NULL",
            self.oid,
            file_id,
        )

    def read(self, file):
        body = path_for(self.root, file).read_bytes()
        if hashlib.sha256(body).hexdigest() != file["sha256"]:
            raise ValueError("文件完整性校验未通过")
        return body

    def download(self, file_id):
        file = self.file(file_id)
        self.log("下载", file, file)
        return file["filename"], self.read(file)

    def upload(self, category, filename, body):
        validate(category, filename)
        validate_size(body)
        if category == "整改版":
            self.require("待客户整改", "复查中")
            self.quota()
            if self.rows(
                """SELECT 1 FROM audit_file f WHERE order_id=? AND category='整改版'
                         AND NOT EXISTS(SELECT 1 FROM audit_review r WHERE r.file_id=f.file_id)""",
                self.oid,
            ):
                raise ValueError("请先完成上一份整改版的复查")
        elif category == "报告":
            self.require("人工审核中", "单人两遍复核中", "复查中")
        else:
            self.require("待资料", "待初审", "AI处理中", "人工审核中", "单人两遍复核中")
            self.invalidate()
            self.clear_analysis("requirements")
            if category == "投标文件":
                self.clear_analysis("price")
            self.reset_confirmations()
        file = self.save(category, filename, body)
        if category == "投标文件":
            self.update(bid_version=f"V{file['version']}")
        return file

    def purge(self):
        self.require("已完成")
        files = self.rows("SELECT * FROM audit_file WHERE order_id=? AND deleted_at IS NULL", self.oid)
        paths = [path_for(self.root, f) for f in files]
        # 先校验所有路径。中断后可重试，不因已删除的文件阻塞清理。
        at = now()
        for f, path in zip(files, paths, strict=True):
            path.unlink(missing_ok=True)
            self.log("删除文件", f, {**f, "deleted_at": at})
        self.db.execute("UPDATE audit_file SET deleted_at=? WHERE order_id=?", (at, self.oid))
        self.update(status="按约删除资料")
        return self.order


def local_announcements(root, project_id=None):
    """遍历雷达目录中的普通公告文件，可按标讯 ID 精确筛选。"""
    folders = (root.parent if root.name == "data" else root) / "标书"
    try:
        reject_link(folders)
        candidates = sorted(folders.iterdir())
    except (OSError, ValueError):
        return
    for folder in candidates:
        try:
            reject_link(folder)
            marker, notice = folder / ".id", folder / "公告.txt"
            reject_link(marker)
            if not marker.is_file() or marker.stat().st_size > 4096:
                continue
            tid = marker.read_text("utf-8-sig").strip()
            if not tid or (project_id is not None and tid != str(project_id)):
                continue
            reject_link(notice)
            if notice.is_file() and notice.stat().st_size <= 2 * 1024**2:
                yield tid, notice.read_text("utf-8-sig")
        except (OSError, ValueError):
            continue


def local_announcement(root, project_id):
    return next((body for _, body in local_announcements(root, str(project_id))), "")
