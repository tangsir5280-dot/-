"""用原服务 send 协议起回环服务器，验证两处接入钩子。"""

import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

from bidcheck import call, init
from bidcheck.http import allow_bid, handle


class LocalHTTP(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        db = self.db = Path(directory.name) / "radar.db"
        with closing(sqlite3.connect(db)) as con:
            con.executescript("""
                CREATE TABLE tenders(id TEXT PRIMARY KEY,title TEXT,buyer TEXT,
                    region TEXT,url TEXT,deadline TEXT,category TEXT);
                INSERT INTO tenders VALUES ('x','项目','单位','福建','','','');
            """)
        init(db)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, code, body, ctype="application/json"):
                payload = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                if not handle(self, db):
                    self.send(200, {"original": True})

            def do_POST(self):
                if handle(self, db):
                    return
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/bid" and allow_bid(self, db, data):
                    self.send(200, {"queued": True})

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = server.server_port
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def request(self, path, data=None, **headers):
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            if data is None:
                conn.request("GET", path, headers=headers)
            else:
                if isinstance(data, bytes):
                    headers["Content-Type"] = "application/octet-stream"
                else:
                    headers["Content-Type"] = "application/json"
                    data = json.dumps(data)
                conn.request("POST", path, data, headers)
            response = conn.getresponse()
            return response.status, response.read()

    def test_local_origin_and_fallback(self):
        self.assertIn("不承诺中标", self.request("/api/audit/page?id=x")[1].decode())
        self.assertTrue(json.loads(self.request("/api/list")[1])["original"])
        self.assertEqual(self.request("/api/audit/index", {}, Origin="https://example.invalid")[0], 403)
        self.assertEqual(self.request("/api/audit/page", Host="example.invalid")[0], 403)
        self.assertEqual(self.request("/api/audit/bid", {})[0], 404)

    def test_bid_guard_and_conflict(self):
        self.assertEqual(self.request("/api/bid", dict(id="x"))[0], 400)
        self.assertEqual(self.request("/api/bid", dict(id="x", customer_id="甲"))[0], 200)
        self.assertEqual(self.request("/api/bid", dict(id="x", customer_id="乙"))[0], 409)
        order = json.loads(self.request("/api/audit/draft", dict(project_id="x", customer_id="乙"))[1])
        result = self.request("/api/audit/check", dict(order_id=order["order_id"]))
        self.assertEqual(json.loads(result[1])["status"], "冲突拒单")

    def test_binary_upload_and_download(self):
        oid = call(self.db, "draft", project_id="x", customer_id="甲")["order_id"]
        call(self.db, "check", order_id=oid)
        call(self.db, "advance", order_id=oid, status="待付款")
        call(self.db, "pay", order_id=oid, amount=499, method="现金")
        args = urlencode(dict(order_id=oid, category="投标文件", filename="原件.pdf"))
        body = b"\x00\xffBIN"
        code, raw = self.request("/api/audit/upload?" + args, body)
        self.assertEqual(code, 200)
        file_id = json.loads(raw)["file_id"]
        self.assertEqual(
            self.request("/api/audit/download", dict(order_id=oid, file_id=file_id)), (200, body)
        )
