#!/usr/bin/env python3
"""标讯雷达看板：http://127.0.0.1:8765 （只监听本机）"""
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, "data", "radar.db")
PY = os.path.join(BASE, ".venv", "bin", "python")
STATUSES = ["新", "要投", "待定", "不投"]

# -I 模式不自动加入脚本目录。
sys.path.insert(0, BASE)
import bidcheck
from bidcheck.http import FrameProtection, allow_bid, handle

bidcheck.init(DB)


def q(sql, args=()):
    with closing(sqlite3.connect(DB, timeout=30)) as c:
        c.row_factory = sqlite3.Row
        rows = [dict(x) for x in c.execute(sql, args)]
        c.commit()
        return rows


def bid_dir(tid):
    root = os.path.join(BASE, "标书")
    if not os.path.isdir(root):
        return None
    for d in os.listdir(root):
        p = os.path.join(root, d, ".id")
        if os.path.exists(p) and Path(p).read_text().strip() == tid:
            return os.path.join(root, d)
    return None


class H(FrameProtection, BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json; charset=utf-8"):
        b = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if handle(self, DB):
            return
        u = urlparse(self.path)
        if u.path == "/":
            return self.send(200, Path(BASE, "dashboard.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/list":
            rows = q("SELECT * FROM tenders ORDER BY first_seen DESC, score DESC")
            runs = q("SELECT ts, source, fetched, new, error FROM runs WHERE ts=(SELECT MAX(ts) FROM runs)")
            return self.send(200, {"rows": rows, "runs": runs})
        self.send(404, {"err": "not found"})

    def do_POST(self):
        if handle(self, DB):
            return
        u = urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0:
                raise ValueError
            data = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(data, dict):
                raise ValueError
        except (ValueError, RecursionError, OverflowError):
            return self.send(400, {"err": "请求格式错误"})
        tid = data.get("id", "")
        if u.path == "/api/status":
            st = data.get("status")
            if st not in STATUSES:
                return self.send(400, {"err": "bad status"})
            q("UPDATE tenders SET status=?, note=COALESCE(?, note) WHERE id=?", (st, data.get("note"), tid))
            return self.send(200, {"ok": True})
        if u.path == "/api/note":
            q("UPDATE tenders SET note=? WHERE id=?", (data.get("note", ""), tid))
            return self.send(200, {"ok": True})
        if u.path == "/api/bid":
            argv = [PY, "-I", os.path.join(BASE, "gen_bid.py"), tid]

            def start(con):
                # 与独家锁共用事务，启动失败时一并回滚。
                update = con.execute("UPDATE tenders SET bid_state='排队中', status='要投' WHERE id=?", (tid,))
                if update.rowcount != 1:
                    raise ValueError("标讯状态不允许写标")
                with open(os.path.join(BASE, "logs", "gen_bid.log"), "a") as log:
                    subprocess.Popen(argv, cwd=BASE, stdout=log, stderr=log, start_new_session=True)

            if not allow_bid(self, DB, data, start):
                return
            return self.send(200, {"ok": True})
        if u.path == "/api/open":
            d = bid_dir(tid) if tid else os.path.join(BASE, data.get("dir", "商务标资料库"))
            if d and os.path.isdir(d):
                subprocess.run(["open", d])
                return self.send(200, {"ok": True})
            return self.send(404, {"err": "还没有标书目录"})
        if u.path == "/api/run":
            with open(os.path.join(BASE, "logs", "radar.log"), "a") as log:
                subprocess.Popen([PY, "-I", os.path.join(BASE, "radar.py")], cwd=BASE,
                                 stdout=log, stderr=log, start_new_session=True)
            return self.send(200, {"ok": True})
        self.send(404, {"err": "not found"})


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    with ThreadingHTTPServer(("127.0.0.1", port), H) as server:
        if port == 0:
            print(server.server_port, flush=True)
        server.serve_forever()
