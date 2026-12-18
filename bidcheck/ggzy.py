"""雷达与补录脚本共用的 ggzy 详情补全。体检接口只读已入库的结果。"""

import random
import time
import urllib.request
from html.parser import HTMLParser
from itertools import islice
from urllib.parse import urlsplit

from .announcement import parse_announcement

MAX_DETAILS = 30


def ensure_numbers(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS ggzy_project_number(
        tender_id TEXT PRIMARY KEY REFERENCES tenders(id), project_number TEXT NOT NULL)""")


class BodyText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("head", "script", "style", "noscript"):
            self.hidden += 1
        if tag in ("br", "p", "div", "tr", "td", "th", "li", "section"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("head", "script", "style", "noscript"):
            self.hidden = max(0, self.hidden - 1)
        if tag in ("p", "div", "tr", "li", "section"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch_detail(url):
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.netloc != "www.ggzy.gov.cn"
        or "/html/b/" not in parsed.path
    ):
        raise ValueError("非 ggzy 详情地址")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=12) as response:
        limit = 4 * 1024**2
        body = response.read(limit + 1)
        if len(body) > limit:
            raise ValueError("详情页过大")
        charset = response.headers.get_content_charset()
    parser = BodyText()
    parser.feed(body.decode(charset or "utf-8"))
    parser.close()
    return parse_announcement("".join(parser.parts))


def enrich(conn, rows, log, *, dry_run=False):
    """输入已去重的候选记录。抓取及等待期间不持有写锁，每条只尝试一次。"""
    if not dry_run:
        ensure_numbers(conn)
    for i, row in enumerate(islice(rows, MAX_DETAILS)):
        tid = row["id"]
        if i:
            time.sleep(random.uniform(2, 4))
        try:
            detail = fetch_detail(row["url"])
            changes = {
                key: detail[field]
                for key, field in (("buyer", "purchaser"), ("deadline", "bid_deadline"))
                if detail[field] and not (row[key] or "").strip()
            }
            if detail["project_number"] and not row.get("project_number"):
                changes["project_number"] = detail["project_number"]
            if not changes:
                log("ggzy 详情无可补字段", tid)
                continue
            if dry_run:
                print(tid, changes)
                continue
            with conn:
                for key in ("buyer", "deadline"):
                    if key in changes:
                        conn.execute(
                            f"UPDATE tenders SET {key}=? WHERE id=? AND trim(coalesce({key},''))=''",
                            (changes[key], tid),
                        )
                if "project_number" in changes:
                    conn.execute(
                        "INSERT OR IGNORE INTO ggzy_project_number VALUES(?, ?)",
                        (tid, changes["project_number"]),
                    )
        except Exception as exc:
            log("ggzy 详情补全失败", tid, exc)
