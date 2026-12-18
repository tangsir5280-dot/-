#!/usr/bin/env python3
"""标讯雷达：抓取 → 去重 → 过滤 → Claude 打分 → 入库 → 桌面通知。
用法: radar.py [--no-score] [--only ggzy,cmcc,telecom,ccgp]
"""
import json, os, random, re, sqlite3, subprocess, sys, time, fcntl
import urllib.request, urllib.parse
from datetime import datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, "data", "radar.db")
LOG = os.path.join(BASE, "logs", "radar.log")
BJ = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
sys.path.insert(0, BASE)  # 看板用 -I 启动，显式加入部署目录。
from bidcheck.announcement import is_auction
from bidcheck.ggzy import MAX_DETAILS, ensure_numbers, screened_details

CFG = {}


def now():
    return datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")


def log(*a):
    line = f"[{now()}] " + " ".join(str(x) for x in a)
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript("""
    CREATE TABLE IF NOT EXISTS tenders(
      id TEXT PRIMARY KEY, source TEXT, title TEXT, url TEXT, region TEXT,
      notice_type TEXT, publish_time TEXT, deadline TEXT, buyer TEXT, kw TEXT,
      first_seen TEXT, score INTEGER, category TEXT, reason TEXT, risk TEXT,
      status TEXT DEFAULT '新', note TEXT DEFAULT '', bid_state TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS runs(ts TEXT, source TEXT, fetched INT, new INT, error TEXT);
    """)
    return c


def sleep(a, b):
    time.sleep(random.uniform(a, b))


def http(url, data=None, headers=None, json_body=None):
    h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}
    h.update(headers or {})
    body = None
    if json_body is not None:
        body = json.dumps(json_body, ensure_ascii=False).encode()
        h["Content-Type"] = "application/json"
    elif data is not None:
        body = urllib.parse.urlencode(data).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    last = None
    for i in range(3):   # 本机走系统代理，偶发 503/断连，重试
        try:
            req = urllib.request.Request(url, data=body, headers=h)
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            last = e
            time.sleep(3 + i * 4)
    raise last


# ---------------- 各来源 ----------------
def notice_body(record):
    return record.get("body") or record.get("content") or record.get("text") or record.get("announcement") or ""


def src_ggzy(kws, days):
    end = datetime.now(BJ).date()
    beg = end - timedelta(days=days)
    for kw, page in ((k, pg) for k in kws for pg in (1, 2)):
        d = http("https://www.ggzy.gov.cn/information/pubTradingInfo/getTradList",
                 data={"SOURCE_TYPE": "1", "DEAL_TIME": "02", "TIMEBEGIN": str(beg),
                       "TIMEEND": str(end + timedelta(days=1)), "FINDTXT": kw, "PAGENUMBER": str(page)},
                 headers={"Referer": "https://www.ggzy.gov.cn/deal/dealList.html"})
        if d.get("code") == 829:
            raise RuntimeError("公共资源交易平台要求验证码，本轮跳过")
        for r in (d.get("data") or {}).get("records") or []:
            yield dict(id="ggzy:" + r["id"], source="公共资源交易平台", title=r.get("title") or "",
                       url="https://www.ggzy.gov.cn" + (r.get("url") or "").replace("/html/a/", "/html/b/", 1), region=r.get("provinceText") or "",
                       notice_type=r.get("informationTypeText") or "", publish_time=r.get("publishTime") or "",
                       deadline=r.get("deadline") or "", buyer="", kw=kw,
                       body=notice_body(r))
        sleep(1.5, 3)


def src_cmcc(kws, days):
    cutoff = (datetime.now(BJ) - timedelta(days=days)).strftime("%Y-%m-%d")
    for kw in kws:
        d = http("https://b2b.10086.cn/api-b2b/api-sync-es/white_list_api/b2b/publish/queryList",
                 json_body={"name": kw, "publishType": "PROCUREMENT", "purchaseType": "", "companyType": "",
                            "size": 20, "current": 1, "sfactApplColumn5": "PC"},
                 headers={"Referer": "https://b2b.10086.cn/"})
        for r in (d.get("data") or {}).get("content") or []:
            if (r.get("publishDate") or "") < cutoff:
                continue
            url = ("https://b2b.10086.cn/#/noticeDetail?publishId=%s&publishUuid=%s&publishType=%s&publishOneType=%s"
                   % (r["id"], r.get("uuid", ""), r.get("publishType", "PROCUREMENT"), r.get("publishOneType", "PROCUREMENT")))
            yield dict(id="cmcc:" + r["id"], source="中国移动采购网", title=r.get("name") or "", url=url,
                       region=r.get("companyTypeName") or "", notice_type=r.get("publishOneType_dictText") or "",
                       publish_time=r.get("publishDate") or "", deadline=r.get("backDate") or "",
                       buyer="中国移动" + (r.get("companyTypeName") or ""), kw=kw, body=notice_body(r))
        sleep(1.5, 3)


def src_telecom(kws, days):
    cutoff = (datetime.now(BJ) - timedelta(days=days)).strftime("%Y-%m-%d")
    for kw in kws:
        d = http("https://caigou.chinatelecom.com.cn/portal/base/announcementJoin/queryListNew",
                 json_body={"pageNum": 1, "pageSize": 20, "title": kw, "provinceCode": "", "noticeSummary": ""},
                 headers={"Referer": "https://caigou.chinatelecom.com.cn/search"})
        for r in ((d.get("data") or {}).get("pageInfo") or {}).get("list") or []:
            if (r.get("createDate") or "") < cutoff or r.get("isCancel"):
                continue
            url = ("https://caigou.chinatelecom.com.cn/DeclareDetails?id=%s&type=1&docTypeCode=%s&securityViewCode=%s"
                   % (r.get("docId"), r.get("docTypeCode"), r.get("securityViewCode")))
            yield dict(id="telecom:" + str(r["id"]), source="中国电信阳光采购网", title=r.get("docTitle") or "", url=url,
                       region=r.get("provinceName") or "", notice_type=r.get("docType") or "",
                       publish_time=r.get("createDate") or "", deadline=r.get("pEndDate") or "",
                       buyer="中国电信" + (r.get("provinceName") or ""), kw=kw, body=notice_body(r))
        sleep(1.5, 3)


def src_ccgp(kws, days):
    from playwright.sync_api import sync_playwright
    time_type = "1" if days <= 3 else "2"   # 1=近3日 2=近1周
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome", headless=True)
        ctx = b.new_context(locale="zh-CN", user_agent=UA)
        pg = ctx.new_page()
        try:
            pg.goto("https://www.ccgp.gov.cn/", wait_until="domcontentloaded", timeout=40000)
        except Exception:
            pass
        sleep(3, 5)
        try:
            for kw in kws:
                url = ("https://search.ccgp.gov.cn/bxsearch?searchtype=1&page_index=1&bidSort=0&pinMu=0&bidType=0"
                       "&dbselect=bidx&timeType=%s&kw=%s" % (time_type, urllib.parse.quote(kw)))
                for i in range(2):
                    try:
                        pg.goto(url, wait_until="domcontentloaded", timeout=40000)
                        break
                    except Exception:
                        if i:
                            raise
                        sleep(8, 12)
                sleep(1.5, 2.5)
                if "频繁" in pg.title() or "403" in pg.title():
                    raise RuntimeError("政府采购网提示访问频繁，本轮剩余关键词跳过")
                for li in pg.query_selector_all("ul.vT-srch-result-list-bid li"):
                    a = li.query_selector("a")
                    sp = li.query_selector("span")
                    if not a:
                        continue
                    href = a.get_attribute("href") or ""
                    meta = [x.strip() for x in (sp.inner_text() if sp else "").replace("\n", "|").split("|") if x.strip()]
                    buyer = next((x.split("：", 1)[1] for x in meta if x.startswith("采购人")), "")
                    ntype = next((x for x in meta if "公告" in x or "公示" in x), "")
                    region = meta[-1] if meta else ""
                    m = re.search(r"t\d{8}_(\d+)", href)
                    yield dict(id="ccgp:" + (m.group(1) if m else href), source="中国政府采购网",
                               title=a.inner_text().strip(), url=href, region=region, notice_type=ntype,
                               publish_time=(meta[0] if meta else "").replace(".", "-"), deadline="",
                               buyer=buyer, kw=kw, body="\n".join(meta))
                sleep(6, 12)   # 政采网反爬严，放慢
        finally:
            b.close()


SOURCES = {"ggzy": (src_ggzy, "关键词"), "cmcc": (src_cmcc, "关键词"),
           "telecom": (src_telecom, "关键词"), "ccgp": (src_ccgp, "政采网关键词")}


# ---------------- 过滤 ----------------
def keep(t):
    if is_auction(t["title"], notice_body(t)):
        return False
    text = t["title"] + " " + t["notice_type"]
    if any(w in text for w in CFG["排除公告类型词"]):
        return False
    if any(w in t["title"] for w in CFG["排除词"]):
        return False
    # 招标类型字段为空时，按标题判断是否像采购公告
    if t["notice_type"] and not any(w in text for w in CFG["保留公告类型词"] + ["公告", "采购"]):
        return False
    return True


# ---------------- Claude 打分 ----------------
SCORE_PROMPT = """你是投标顾问。我方能力：{cap}
下面是今天抓到的招标公告（JSON 数组，只有标题等元信息）。对每条判断是否适合我方投标，输出 JSON 数组，每项：
{{"id":原id, "score":0-100 匹配度(广告/视频/设计/宣传/新媒体类核心业务给高分；只是沾边或以硬件/工程/印刷为主给低分), "category":"视频|平面设计|宣传物料|新媒体|活动策划|AI/数字人|其他", "reason":"一句话理由(≤30字)", "risk":"可能的门槛或风险(≤25字，如需特定资质/本地服务/预算低，未知写'需看招标文件')"}}
只输出 JSON 数组，不要任何其他文字。
公告：
{items}"""


def score(conn):
    rows = conn.execute("SELECT id,title,region,notice_type,buyer,deadline FROM tenders WHERE score IS NULL").fetchall()
    if not rows:
        return 0
    n = 0
    for i in range(0, len(rows), 25):
        batch = [dict(r) for r in rows[i:i + 25]]
        prompt = SCORE_PROMPT.format(cap=CFG["公司能力"], items=json.dumps(batch, ensure_ascii=False))
        try:
            out = subprocess.run(["claude", "-p", "--model", CFG.get("AI打分模型", "sonnet"), prompt],
                                 capture_output=True, text=True, timeout=400, cwd=BASE).stdout
            m = re.search(r"\[.*\]", out, re.S)
            res = json.loads(m.group(0)) if m else []
        except Exception as e:
            log("打分失败", e)
            continue
        for r in res:
            try:
                conn.execute("UPDATE tenders SET score=?,category=?,reason=?,risk=? WHERE id=?",
                             (int(r.get("score", 0)), r.get("category", ""), r.get("reason", ""), r.get("risk", ""), r["id"]))
                n += 1
            except Exception:
                pass
        conn.commit()
    return n


def notify(conn, since):
    hi = conn.execute("SELECT title,score FROM tenders WHERE first_seen>=? AND score>=60 ORDER BY score DESC", (since,)).fetchall()
    if not hi:
        return
    msg = f"新增 {len(hi)} 条高匹配标讯，最高：{hi[0]['title'][:30]}（{hi[0]['score']}分）"
    subprocess.run(["osascript", "-e", f'display notification "{msg.replace(chr(34), "")}" with title "标讯雷达" sound name "Glass"'])


def insert_tender(conn, t):
    conn.execute("INSERT INTO tenders(id,source,title,url,region,notice_type,publish_time,deadline,buyer,kw,first_seen) "
                 "VALUES(:id,:source,:title,:url,:region,:notice_type,:publish_time,:deadline,:buyer,:kw,:first_seen)", t)


def insert_ggzy(conn, pending):
    """在入库前筛掉仅正文可判别的拍卖。请求间不持有数据库写锁。"""
    ensure_numbers(conn)
    rows = pending.values()
    if len(pending) > MAX_DETAILS:
        # 落选的拍卖和超时的详情下轮还会出现，按 ID 接续，避免它们一直占满名额。
        conn.execute("CREATE TABLE IF NOT EXISTS ggzy_screen_cursor(last_id TEXT)")
        prev = conn.execute("SELECT last_id FROM ggzy_screen_cursor").fetchone()
        after = prev[0] if prev else ""
        ids = sorted(pending, key=lambda tid: (tid <= after, tid))[:MAX_DETAILS]
        rows = [pending[tid] for tid in ids]
        with conn:
            conn.execute("INSERT OR REPLACE INTO ggzy_screen_cursor(rowid, last_id) VALUES(1, ?)", (ids[-1],))
        log("ggzy 超出详情限额，暂缓入库", len(pending) - MAX_DETAILS, "条")

    new = 0
    for t, detail in screened_details(rows, log):
        t["buyer"] = t["buyer"] or detail["purchaser"]
        t["deadline"] = t["deadline"] or detail["bid_deadline"]
        try:
            with conn:
                insert_tender(conn, t)
                if detail["project_number"]:
                    conn.execute("INSERT OR IGNORE INTO ggzy_project_number VALUES(?, ?)",
                                 (t["id"], detail["project_number"]))
            new += 1
        except sqlite3.Error as exc:
            log("ggzy 入库失败", t["id"], exc)
    return new


def main():
    with open(os.path.join(BASE, "config.json"), encoding="utf-8") as config:
        CFG.update(json.load(config))
    os.makedirs(os.path.join(BASE, "logs"), exist_ok=True)
    lock = open(os.path.join(BASE, "data", ".lock") if os.path.isdir(os.path.join(BASE, "data")) else os.path.join(BASE, ".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        log("上一轮还在运行，跳过")
        return
    only = None
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1].split(",")
    conn = db()
    start = now()
    days = CFG.get("回看天数", 3)
    total_new = 0
    for key, (fn, kwkey) in SOURCES.items():
        if only and key not in only:
            continue
        pending = {}
        fetched = new = 0
        err = ""
        try:
            for t in fn(CFG[kwkey], days):
                fetched += 1
                if not keep(t):
                    continue
                cur = conn.execute("SELECT kw FROM tenders WHERE id=?", (t["id"],)).fetchone()
                if cur:
                    if t["kw"] not in (cur["kw"] or "").split(","):
                        conn.execute("UPDATE tenders SET kw=? WHERE id=?", ((cur["kw"] + "," + t["kw"]).strip(","), t["id"]))
                    continue
                t.pop("body", None)
                t["first_seen"] = start
                if key == "ggzy" and "/html/b/" in t["url"]:
                    # 同一标讯可能命中多个关键词。等详情排除拍卖后才写入、打分。
                    candidate = pending.setdefault(t["id"], t)
                    if t["kw"] not in candidate["kw"].split(","):
                        candidate["kw"] += "," + t["kw"]
                    continue
                insert_tender(conn, t)
                new += 1
        except Exception as e:
            err = str(e)[:300]
        conn.commit()
        if pending:
            new += insert_ggzy(conn, pending)
        conn.execute("INSERT INTO runs VALUES(?,?,?,?,?)", (start, key, fetched, new, err))
        conn.commit()
        total_new += new
        log(f"{key}: 抓到 {fetched} 条，新增 {new} 条", ("错误: " + err) if err else "")
    if "--no-score" not in sys.argv:
        log("AI 打分完成", score(conn), "条")
    notify(conn, start)
    conn.close()
    lock.close()
    log("本轮结束，新增", total_new)


if __name__ == "__main__":
    main()
