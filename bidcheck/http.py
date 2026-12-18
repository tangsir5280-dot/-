"""在原 BaseHTTPRequestHandler 中调用。仅接收本机同源 JSON 及二进制上传。"""

import json
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from . import SCOPED, Conflict, call
from .storage import MAX_FILE

PREFIX = "/api/audit/"
PAGE = Path(__file__).with_name("static") / "audit.html"


def local(handler):
    host = handler.headers.get("Host")
    expected = f"127.0.0.1:{handler.server.server_port}"
    return (
        host == expected
        and handler.headers.get("Origin", "http://" + expected) == "http://" + expected
        and (handler.headers.get("Sec-Fetch-Site") not in ("cross-site", "same-site"))
    )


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
            length = int(handler.headers.get("Content-Length", 0))
            upload = action == "upload"
            if not 0 < length <= (MAX_FILE if upload else 2 * 1024**2):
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
                data = json.loads(body, parse_float=str)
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


def allow_bid(handler, db, data):
    """写标书入口在排队前调用。锁定失败时已向客户端返回错误。"""
    if not local(handler):
        handler.send(403, {"err": "仅限本机同源操作"})
        return False
    try:
        call(
            db,
            "bid",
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
    except sqlite3.Error:
        handler.send(500, {"err": "独家锁登记失败，未排队"})
    return False
