"""雷达与补录脚本共用的 ggzy 详情补全。体检接口只读已入库的结果。"""

import random
import time
import urllib.request
from html.parser import HTMLParser
from itertools import islice
from urllib.parse import urlsplit

from .announcement import is_auction, parse_announcement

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
    text = "".join(parser.parts)
    if is_auction("", text):
        return None
    return parse_announcement(text)


def screened_details(rows, log):
    """只返回已核验的非拍卖详情。调用方在请求和等待期间不持有写锁。"""
    for i, row in enumerate(islice(rows, MAX_DETAILS)):
        if i:
            time.sleep(random.uniform(2, 4))
        try:
            detail = fetch_detail(row["url"])
        except Exception as exc:
            log("ggzy 详情读取失败", row["id"], exc)
            continue
        if detail is None:
            log("ggzy 跳过资产拍卖", row["id"])
            continue
        yield row, detail


def enrich(conn, rows, log, *, dry_run=False):
    """历史补录只补空字段，单条失败不影响后续。"""
    if not dry_run:
        ensure_numbers(conn)
    for row, detail in screened_details(rows, log):
        tid = row["id"]
        try:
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
