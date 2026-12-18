"""从方案提取检查点、报价、收件与协议原文。"""
import re
from pathlib import Path

OUT = Path(__file__).resolve().parents[1]
SOURCE = (OUT.parent / "docs/bid-check-plan.md").read_text(encoding="utf-8")
COLORS = dict(zip("🔴🟠🟡⚪", "红橙黄灰"))


def between(start, end):
    return SOURCE.split(start, 1)[1].split(end, 1)[0].strip()


def rows(section):
    return [[v.strip().replace("**", "") for v in line.strip("|").split("|")]
            for line in section.splitlines() if line.startswith("| ")][1:]


def rules():
    data = []
    for line in between("## 1.2 规则依据", "**合计100条").splitlines():
        group = re.match(r"## ([A-L]组)：(.+?)（", line)
        if group:
            label = " ".join(group.groups())
        if re.match(r"\| \d{3} \|", line):
            key, check, basis, risk, method = map(str.strip, line.strip("|").split("|"))
            data.append([key, label, check, basis, COLORS[risk], method])
    if [r[0] for r in data] != [f"{i:03}" for i in range(1, 101)]:
        raise ValueError("方案规则缺失或编号顺序改变，请核对原文")
    return data


PRICES = rows(between("## 6.1 正式对外报价单", "### 计价口径"))
PLANS = [name + price for name, price in zip(["基础版", "标准版", "深度版"], PRICES[0][1:])]
MATERIALS = rows(between("## 5.3 第二阶段", "### 建议文件夹"))
BANNED = [line[2:].rstrip("。") for line in between("### 明确禁止客户提交", "## 5.4").splitlines()
          if line.startswith("- ")]
CONSENT = [re.sub(r"\n +", "", p) for p in between("《投标文件审核授权及保密确认书》", "□ 已阅读").split("\n\n")[1:]]
ARTICLES = re.findall(r"### (第.+?)\n\n(.*?)(?=\n### |\Z)",
                      between("## 6.3 服务协议", "## 6.4 单笔").removesuffix("---").strip(), re.S)
if list(map(len, (PRICES, MATERIALS, BANNED, CONSENT, ARTICLES))) != [24, 20, 8, 10, 9]:
    raise ValueError("方案表格或条款数量改变，请核对脚本")
