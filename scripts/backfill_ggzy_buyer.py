#!/usr/bin/env python3
"""分批补录采购人为空的 ggzy 标讯。默认只读预览，显式 --apply 才写入。"""

import argparse
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from bidcheck.ggzy import MAX_DETAILS, enrich


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=BASE / "data/radar.db")
    parser.add_argument("--after", default="", help="从上一批末尾的标讯 ID 之后继续")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="仅预览（默认）")
    mode.add_argument("--apply", dest="dry_run", action="store_false", help="补写空字段")
    args = parser.parse_args(argv)
    uri = args.db.resolve().as_uri() + ("?mode=ro" if args.dry_run else "?mode=rw")
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as conn:
        conn.row_factory = sqlite3.Row
        has_numbers = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ggzy_project_number'"
        ).fetchone()
        rows = conn.execute("""
            SELECT id, buyer, deadline, url FROM tenders
            WHERE id GLOB 'ggzy:*' AND id > ? AND trim(coalesce(buyer,''))=''
              AND url LIKE 'https://www.ggzy.gov.cn/%html/b/%'
            ORDER BY id LIMIT ?
        """, (args.after, MAX_DETAILS)).fetchall()
        batch = [dict(row) for row in rows]
        if has_numbers:
            for row in batch:
                stored = conn.execute(
                    "SELECT project_number FROM ggzy_project_number WHERE tender_id=?", (row["id"],)
                ).fetchone()
                if stored:
                    row["project_number"] = stored[0]
        enrich(conn, batch, lambda *msg: print(*msg, file=sys.stderr), dry_run=args.dry_run)
        if len(batch) == MAX_DETAILS:
            print("下一批使用 --after", batch[-1]["id"], file=sys.stderr)


if __name__ == "__main__":
    main()
