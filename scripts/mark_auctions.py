#!/usr/bin/env python3
"""只读列出本地拍卖标讯。显式 --apply 才标为不投，保留原备注。"""

import argparse
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from bidcheck.announcement import is_auction
from bidcheck.storage import local_announcements

PREFIX = "[拍卖自动排除]"


def auctions(conn, root):
    # 原雷达表不存正文。兼容带正文列的库，以及按 .id 归档的公告。
    archived = {tid for tid, body in local_announcements(root) if is_auction("", body)}
    columns = {row[1] for row in conn.execute("PRAGMA table_info(tenders)")}
    bodies = [key for key in ("body", "content", "text", "announcement") if key in columns]
    fields = ", ".join(["id", "title", *bodies])
    for tid, title, *values in conn.execute(f"SELECT {fields} FROM tenders ORDER BY id"):
        if str(tid) in archived or is_auction(title) or any(is_auction("", value) for value in values):
            yield tid, title


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=BASE / "data/radar.db")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只读列出（默认）")
    mode.add_argument("--apply", action="store_true", help="标记为不投")
    args = parser.parse_args(argv)
    db = args.db.resolve()
    uri = db.as_uri() + ("?mode=rw" if args.apply else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as conn:
        matches = list(auctions(conn, db.parent))
        for tid, title in matches:
            print(tid, title or "", sep="\t")
        if args.apply:
            with conn:
                conn.executemany("""
                    UPDATE tenders SET status='不投',
                        note=CASE WHEN instr(note, :prefix)=1 THEN note
                                  ELSE :prefix || coalesce(note, '') END
                    WHERE id=:id
                """, ({"prefix": PREFIX, "id": tid} for tid, _ in matches))


if __name__ == "__main__":
    main()
