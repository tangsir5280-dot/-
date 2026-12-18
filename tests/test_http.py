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
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from bidcheck import call, init
from bidcheck.http import FrameProtection, allow_bid, handle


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

        start_process = self.start_process = Mock()

        class Handler(FrameProtection, BaseHTTPRequestHandler):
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

                def start(con):
                    con.execute("UPDATE tenders SET region='排队' WHERE id=?", (data["id"],))
                    return start_process()

                if self.path == "/api/bid" and allow_bid(self, db, data, start):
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
                    headers.setdefault("Content-Type", "application/octet-stream")
                else:
                    headers["Content-Type"] = "application/json"
                    data = json.dumps(data)
                conn.request("POST", path, data, headers)
            response = conn.getresponse()
            self.assertEqual(response.headers.get_all("X-Frame-Options"), ["DENY"])
            self.assertEqual(response.headers.get_all("Content-Security-Policy"), ["frame-ancestors 'none'"])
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

    def test_loopback_hosts_and_exact_origins(self):
        for name in ("127.0.0.1", "localhost", "[::1]"):
            host = f"{name}:{self.port}"
            with self.subTest(host=host):
                for origin in ({}, {"Origin": "http://" + host}):
                    self.assertEqual(self.request("/api/audit/index", {}, Host=host, **origin)[0], 200)
        for host, origin in (
            ("localhost", "127.0.0.1"), ("localhost.evil", "localhost.evil"),
            ("127.0.0.1", "evil"), ("[::2]", "[::2]"), ("127.0.0.2", "127.0.0.2"),
        ):
            headers = dict(Host=f"{host}:{self.port}", Origin=f"http://{origin}:{self.port}")
            self.assertEqual(self.request("/api/audit/index", {}, **headers)[0], 403)
        for headers in ({"Host": "localhost:1"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.request("/api/audit/index", {}, **headers)[0], 403)

    def test_bid_validation_and_start_rollback(self):
        data = dict(id="x", customer_id="甲")
        self.assertEqual(self.request("/api/bid", data, Host="fake.invalid")[0], 403)
        self.assertEqual(self.request("/api/bid", dict(id="x", customer_id=" "))[0], 400)
        self.start_process.assert_not_called()
        for error, status in ((ValueError(), 400), (OSError(), 500)):
            self.start_process.side_effect = error
            self.assertEqual(self.request("/api/bid", data)[0], status)
            self.assertEqual(call(self.db, "index")["locks"], [])
            self.assertEqual(call(self.db, "prefill", project_id="x")["region"], "福建")
        self.start_process.side_effect = None
        self.start_process.return_value = False
        self.assertEqual(self.request("/api/bid", data)[0], 400)
        self.assertFalse(call(self.db, "index")["locks"])
        self.start_process.return_value = None
        self.assertEqual(self.request("/api/bid", data)[0], 200)
        self.assertEqual(len(call(self.db, "index")["locks"]), 1)
        self.assertEqual(call(self.db, "prefill", project_id="x")["region"], "排队")

    def test_frame_headers_page_json_errors_and_original_route(self):
        for route, data, status in (
            ("/api/audit/page", None, 200), ("/api/audit/index", {}, 200),
            ("/api/audit/missing", None, 404), ("/api/bid", {}, 400), ("/api/list", None, 200),
        ):
            with self.subTest(route=route):
                self.assertEqual(self.request(route, data)[0], status)

    def test_invalid_content_length_returns_fixed_error(self):
        for length in ("bad-length", "+2", "-1", "0_2", "9" * 5000):
            with self.subTest(length=length[:20]):
                code, raw = self.request("/api/audit/index", {}, **{"Content-Length": length})
                self.assertEqual((code, json.loads(raw)), (400, {"err": "请求格式错误"}))
        headers = {"Content-Length": "2", "content-length": "2"}
        code, raw = self.request("/api/audit/index", {}, **headers)
        self.assertEqual((code, json.loads(raw)), (400, {"err": "请求格式错误"}))

    def test_deep_json_returns_fixed_error(self):
        # 3.15 可解析深层数组，随后由 index 拒绝多余参数；旧版在解码时拒绝。
        depth = 50_000
        deep = b'{"a":' + b"[" * depth + b"]" * depth + b"}"
        for body in (deep, b"{", b"\xff"):
            with self.subTest(size=len(body)):
                code, raw = self.request("/api/audit/index", body, **{"Content-Type": "application/json"})
                self.assertEqual(code, 400)
                self.assertNotRegex(raw.decode(), r"(?i)traceback|error|exception")
                allowed = ("请求格式错误", "请核对参数") if body == deep else ("请求格式错误",)
                self.assertIn(json.loads(raw), [{"err": message} for message in allowed])

    @patch("bidcheck.limits.MAX_UPLOAD", 3)
    def test_configurable_upload_limit(self):
        oid = call(self.db, "draft", project_id="x", customer_id="甲")["order_id"]
        call(self.db, "check", order_id=oid)
        call(self.db, "advance", order_id=oid, status="待付款")
        call(self.db, "pay", order_id=oid, amount=499, method="现金")
        params = dict(order_id=oid, category="投标文件", filename="原件.pdf")
        route = "/api/audit/upload?" + urlencode(params)
        self.assertEqual(json.loads(self.request("/api/audit/index", {})[1])["max_upload_bytes"], 3)
        self.assertEqual(self.request(route, b"1234")[0], 400)
        for body in (b"1234", memoryview(b"1234").cast("H")):
            with self.assertRaisesRegex(ValueError, "3 字节"):
                call(self.db, "upload", **params, body=body)
        self.assertEqual(json.loads(self.request(route, b"123")[1])["version"], 1)
