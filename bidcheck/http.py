"""在原 BaseHTTPRequestHandler 中调用。仅接收本机同源 JSON 及二进制上传。"""

import json
import sqlite3
import sys
from pathlib import Path
from subprocess import SubprocessError
from urllib.parse import parse_qs, quote, urlsplit

from . import SCOPED, Conflict, call, limits

PREFIX = "/api/audit/"
PAGE = Path(__file__).with_name("static") / "audit.html"


class FrameProtection:
    """放在 BaseHTTPRequestHandler 之前，统一覆盖页面、下载、原路由和错误。"""

    def end_headers(self):
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        super().end_headers()


def local(handler):
    headers = handler.headers
    hosts = headers.get_all("Host", [])
    origins = headers.get_all("Origin", [])
    port = handler.server.server_port
    return (
        len(hosts) == 1
        and hosts[0].lower() in {f"{name}:{port}" for name in ("127.0.0.1", "localhost", "[::1]")}
        and (not origins or [o.lower() for o in origins] == ["http://" + hosts[0].lower()])
        and headers.get("Sec-Fetch-Site") not in ("cross-site", "same-site")
    )


def content_length(headers):
    lengths = headers.get_all("Content-Length", [])
    raw = lengths[0].strip(" \t") if len(lengths) == 1 else ""
    if not raw.isascii() or not raw.isdecimal():
        raise ValueError("请求格式错误")
    digits = raw.lstrip("0") or "0"
    if len(digits) > len(str(sys.maxsize)):
        raise ValueError("请求格式错误")
    return int(digits)


def handle(handler, db):
    url = urlsplit(handler.path)
    if not url.path.startswith(PREFIX):
        return False
    if not local(handler):
        handler.send(403, {"err": "仅限本机同源操作"})
        return True
    action = url.path[len(PREFIX) :]
    try:
        if handler.command == "GET" and action == "page":
            handler.send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif handler.command != "POST" or action not in SCOPED | {
            "index",
            "draft",
            "prefill",
            "release",
        }:
            handler.send(404, {"err": "无此操作"})
        else:
            length = content_length(handler.headers)
            upload = action == "upload"
            if not 0 < length <= (limits.MAX_UPLOAD if upload else 2 * 1024**2):
                raise ValueError("请求大小无效")
            if handler.headers.get_content_type() != (
                "application/octet-stream" if upload else "application/json"
            ):
                raise ValueError("请求格式错误")
            body = handler.rfile.read(length)
            if len(body) != length:
                raise ValueError("请求不完整")
            if upload:
                data = {k: v[0] for k, v in parse_qs(url.query).items()}
                data["body"] = body
            else:
                try:
                    data = json.loads(body, parse_float=str)
                except (ValueError, RecursionError):
                    raise ValueError("请求格式错误") from None
            result = call(db, action, **data)
            if action == "download":
                name, content = result
                handler.send_response(200)
                handler.send_header("Content-Type", "application/octet-stream")
                handler.send_header(
                    "Content-Disposition", "attachment; filename*=UTF-8''" + quote(name, safe="")
                )
                handler.send_header("Cache-Control", "no-store")
                handler.send_header("Content-Length", str(len(content)))
                handler.end_headers()
                handler.wfile.write(content)
            else:
                handler.send(200, result)
    except Conflict as exc:
        handler.send(409, {"err": str(exc)})
    except ValueError as exc:
        handler.send(400, {"err": str(exc)})
    except (TypeError, KeyError, AttributeError, OverflowError, sqlite3.ProgrammingError):
        handler.send(400, {"err": "请核对参数"})
    except (OSError, sqlite3.Error):
        handler.send(500, {"err": "文件或数据库操作失败，请检查本机目录和数据库"})
    return True


def allow_bid(handler, db, data, start):
    """start(con) 在锁事务内更新标讯并启动子进程，失败须抛出异常。"""
    if not local(handler):
        handler.send(403, {"err": "仅限本机同源操作"})
        return False
    if not callable(start):
        handler.send(500, {"err": "缺少写标启动操作"})
        return False
    try:
        call(
            db,
            "bid",
            start=start,
            project_id=data["id"],
            customer_id=data.get("customer_id", ""),
            project_number=data.get("project_number"),
            actor=data.get("actor", "审核人"),
        )
        return True
    except Conflict as exc:
        handler.send(409, {"err": str(exc)})
    except (KeyError, ValueError, TypeError, AttributeError):
        handler.send(400, {"err": "请核对标讯、实际投标客户和项目编号"})
    except (OSError, sqlite3.Error, SubprocessError, RuntimeError):
        handler.send(500, {"err": "写标启动或登记失败，请核对本机进程和数据库"})
    return False
