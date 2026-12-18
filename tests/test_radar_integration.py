"""按雷达工作目录布局，用隔离模式启动真正的看板服务。"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = """
CREATE TABLE tenders(
    id TEXT PRIMARY KEY, source TEXT, title TEXT, url TEXT, region TEXT,
    notice_type TEXT, publish_time TEXT, deadline TEXT, buyer TEXT, kw TEXT,
    first_seen TEXT, score INTEGER, category TEXT, reason TEXT, risk TEXT,
    status TEXT DEFAULT '新', note TEXT DEFAULT '', bid_state TEXT DEFAULT '');
CREATE TABLE runs(ts TEXT, source TEXT, fetched INT, new INT, error TEXT);
INSERT INTO runs VALUES ('2026-01-01', 'ccgp', 3, 2, NULL);
INSERT INTO tenders (id, title, buyer, first_seen, score) VALUES
    ('a', '广告制作', '采购单位', '2026-01-01', 80),
    ('b', '广告制作补充公告', '采购单位', '2026-01-01', 75),
    ('c', '展台设计 项目编号 FJ-002', '会展中心', '2026-01-02', 65);
"""


class RadarIntegration(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = self.base = Path(directory.name)
        for name in ("server.py", "dashboard.html"):
            shutil.copy(ROOT / "integration/radar" / name, base)
        for name in ("bidcheck", "toolkit/scripts", "docs"):
            shutil.copytree(ROOT / name, base / name, ignore=shutil.ignore_patterns("__pycache__"))
        (base / "data").mkdir()
        (base / "logs").mkdir()
        self.db = base / "data/radar.db"
        with closing(sqlite3.connect(self.db)) as con:
            con.executescript(SCHEMA)

        self.python = base / ".venv/bin/python"
        self.python.parent.mkdir(parents=True)
        self.python.symlink_to(sys.executable)
        (base / "gen_bid.py").write_text(
            "import sys\nassert sys.flags.isolated\nprint(sys.argv[1])\n", encoding="utf8"
        )
        (base / "radar.py").write_text("import sys\nprint(sys.flags.isolated)\n", encoding="utf8")
        # 拦截 macOS 的 open，不打开真实目录。
        opener = base / ".venv/bin/open"
        opener.write_text('#!/bin/sh\nprintf "%s\\n" "$1" > opened.txt\n', encoding="utf8")
        opener.chmod(0o755)
        port_file = base / "port.txt"
        with port_file.open("wb") as output, (base / "server.log").open("wb") as errors:
            self.server = subprocess.Popen(
                [sys.executable, "-I", "server.py", "0"], cwd=base,
                env={**os.environ, "PATH": str(opener.parent) + os.pathsep + os.environ["PATH"]},
                stdout=output, stderr=errors,
            )
        self.addCleanup(self.stop_server)
        self.port = int(self.wait_for_text(port_file))

    def stop_server(self):
        self.server.terminate()
        self.server.wait(timeout=5)

    def wait_for_text(self, path, lines=1):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and self.server.poll() is None:
            if path.exists():
                text = path.read_text("utf8")
                if text.count("\n") >= lines:
                    return text.strip()
            time.sleep(0.02)
        self.fail(f"等待 {path.name} 失败：{(self.base / 'server.log').read_text('utf8')}")

    def request(self, path, data=None, *, host="127.0.0.1", status=200):
        with closing(HTTPConnection(host, self.port, timeout=5)) as conn:
            if data is None:
                conn.request("GET", path)
            else:
                headers = {"Content-Type": "application/json", "Origin": f"http://{host}:{self.port}"}
                conn.request("POST", path, json.dumps(data), headers)
            response = conn.getresponse()
            raw = response.read()
            self.assertEqual(response.status, status, raw)
            self.assertEqual(response.headers.get_all("X-Frame-Options"), ["DENY"])
            if response.headers.get_content_type() == "text/html":
                return raw.decode()
            return json.loads(raw)

    def rows(self, table):
        with closing(sqlite3.connect(self.db)) as con:
            con.row_factory = sqlite3.Row
            return [dict(row) for row in con.execute(f"SELECT * FROM {table} ORDER BY rowid")]

    def test_dashboard_list_and_audit(self):
        dashboard = self.request("/")
        self.assertIn("投标文件体检", dashboard)
        self.assertIn("/api/audit/page?id=", dashboard)
        listing = self.request("/api/list")
        self.assertEqual([row["id"] for row in listing["rows"]], ["c", "a", "b"])
        self.assertEqual(listing["runs"], self.rows("runs"))
        self.assertIn("预约体检", self.request("/api/audit/page?id=c"))
        project = self.request("/api/audit/prefill", {"project_id": "c"})
        self.assertEqual(project["project_number"], "FJ-002")
        self.assertEqual(project["purchaser"], "会展中心")

    def test_original_actions(self):
        self.request("/api/note", {"id": "a", "note": "待核对"})
        self.request("/api/status", {"id": "a", "status": "待定"})
        row = self.rows("tenders")[0]
        self.assertEqual((row["status"], row["note"]), ("待定", "待核对"))
        folder = self.base / "标书/广告制作"
        folder.mkdir(parents=True)
        (folder / ".id").write_text("a")
        self.request("/api/open", {"id": "a"})
        self.assertEqual(Path((self.base / "opened.txt").read_text().strip()).resolve(), folder.resolve())
        self.request("/api/run", {})
        self.assertEqual(self.wait_for_text(self.base / "logs/radar.log"), "1")

    def test_bid_loopback_hosts(self):
        submitted = []
        for host, tid, number in (("localhost", "a", "FJ-001"), ("127.0.0.1", "c", "")):
            with self.subTest(host=host):
                data = dict(id=tid, customer_id="甲公司", project_number=number)
                self.assertEqual(self.request("/api/bid", data, host=host), {"ok": True})
                row = next(row for row in self.rows("tenders") if row["id"] == tid)
                self.assertEqual((row["status"], row["bid_state"]), ("要投", "排队中"))
                submitted.append(tid)
                output = self.wait_for_text(self.base / "logs/gen_bid.log", len(submitted))
                self.assertEqual(output.splitlines(), submitted)
        locks = self.rows("project_exclusivity")
        self.assertEqual([row["project_number"] for row in locks], ["FJ-001", "FJ-002"])

    def test_missing_customer_does_not_queue(self):
        before = self.rows("tenders")
        self.request("/api/bid", {"id": "a"}, status=400)
        self.assertEqual(self.rows("tenders"), before)
        self.assertEqual(self.rows("project_exclusivity"), [])
        self.assertFalse((self.base / "logs/gen_bid.log").exists())

    def test_second_customer_same_project(self):
        self.request("/api/bid", dict(id="a", customer_id="甲公司", project_number="FJ-001"))
        before = self.rows("tenders")
        self.request("/api/bid", dict(id="b", customer_id="乙公司", project_number="FJ001"), status=409)
        self.assertEqual(self.rows("tenders"), before)
        self.assertEqual([row["customer_id"] for row in self.rows("project_exclusivity")], ["甲公司"])
        self.assertEqual(self.wait_for_text(self.base / "logs/gen_bid.log"), "a")

    def test_start_failure_rolls_back_and_allows_retry(self):
        data = dict(id="a", customer_id="甲公司", project_number="FJ-001")
        before = self.rows("tenders")
        # 缺少解释器使 Popen 本身抛错；脚本退出非零属于启动后的失败。
        self.python.unlink()
        self.request("/api/bid", data, status=500)
        self.assertEqual(self.rows("tenders"), before)
        self.assertEqual(self.rows("project_exclusivity"), [])
        self.python.symlink_to(sys.executable)
        self.assertEqual(self.request("/api/bid", data), {"ok": True})
        self.assertEqual(self.wait_for_text(self.base / "logs/gen_bid.log"), "a")
        self.assertEqual(len(self.rows("project_exclusivity")), 1)
