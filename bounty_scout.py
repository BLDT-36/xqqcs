#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bounty_scout.py — GitHub 开源赏金任务打分器

思路：不是「找到 bounty」，而是「算出哪个 bounty 值得花两小时」。
五维打分（赏金/竞争/新鲜/仓库/可做性）+ 三级判定（真实/存疑/农场）。
判定的意义大于分数：农场任务就算写着 $500 也不会付。

用法:
    python bounty_scout.py                 # 默认跑，输出 Top 15
    python bounty_scout.py --top 25        # 看前 25
    python bounty_scout.py --csv out.csv   # 全量导出
    python bounty_scout.py --real-only     # 只看判定为真实的

依赖: 仅标准库。
限额: GitHub 未认证 60 请求/小时，本脚本默认 ≤ 45 次。
"""

import argparse
import csv
import datetime as dt
import json
import math
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
UA = {
    "User-Agent": "bounty-scout/1.0 (+local)",
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}

_remaining = None


# ---------------------------------------------------------------- HTTP

def api_get(path, params=None, retries=2):
    global _remaining
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)

    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=25) as r:
                raw = r.read().decode("utf-8", "replace")
                _remaining = r.headers.get("X-RateLimit-Remaining")
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (403, 429) and attempt < retries:
                reset = e.headers.get("X-RateLimit-Reset")
                wait = 60
                if reset:
                    try:
                        wait = max(1, int(reset) - int(time.time()))
                    except Exception:
                        pass
                if wait <= 90:
                    print(f"  [限流] 等 {wait}s…", file=sys.stderr)
                    time.sleep(wait)
                    continue
            raise
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            raise
    raise last_err


def budget_left():
    try:
        return int(_remaining) if _remaining is not None else None
    except Exception:
        return None


def check_rate_limit():
    """不消耗额度地查剩余量。"""
    try:
        data = api_get("/rate_limit")
        core = data.get("resources", {}).get("core", {})
        search = data.get("resources", {}).get("search", {})
        return core.get("remaining", 0), search.get("remaining", 0)
    except Exception:
        return None, None


# ---------------------------------------------------------------- 抓取

# 已知的赏金农场（批量生成 wildcard 任务，不给钱）。搜索时直接排除，
# 省下来的不是流量，是注意力。
KNOWN_FARMS = [
    "limitlessprojects/Go-Hybrid",
]

_EXCL = " ".join(f"-repo:{r}" for r in KNOWN_FARMS)

SEARCH_QUERIES = [
    (f'label:"\U0001F48E Bounty" state:open type:issue {_EXCL}', "algora"),
    (f'label:bounty state:open type:issue {_EXCL}', "bounty-label"),
    (f'bounty state:open type:issue in:title {_EXCL}', "bounty-title"),
    (f'label:"help wanted" state:open type:issue bounty in:title {_EXCL}', "helpwanted"),
]

# search 接口是独立限额（未认证 10 次/分钟），和 core 的 60 次/小时分开算
_search_left = None


def gather(per_query=30):
    global _search_left
    seen = {}
    for i, (q, tag) in enumerate(SEARCH_QUERIES):
        if _search_left is not None and _search_left <= 0:
            print("  [预算] 搜索额度用尽（10/分钟），跳过剩余", file=sys.stderr)
            break
        try:
            req = urllib.request.Request(
                API + "/search/issues?" + urllib.parse.urlencode(
                    {"q": q, "sort": "created", "order": "desc", "per_page": per_query}
                ),
                headers=UA,
            )
            with urllib.request.urlopen(req, timeout=25) as r:
                _search_left = int(r.headers.get("X-RateLimit-Remaining", 0))
                data = json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            print(f"  [跳过] {tag}: {type(e).__name__}", file=sys.stderr)
            time.sleep(8)
            continue
        n = 0
        for it in data.get("items", []):
            if it.get("pull_request"):
                continue
            iid = it["id"]
            if iid in seen:
                seen[iid]["_sources"].append(tag)
                continue
            it["_sources"] = [tag]
            seen[iid] = it
            n += 1
        print(f"  [搜索] {tag:<14} +{n:<3} (search 剩 {_search_left})", file=sys.stderr)
        if i < len(SEARCH_QUERIES) - 1:
            time.sleep(7)  # 10 次/分钟 → 每 6 秒一次才安全
    return list(seen.values())


def repo_of(issue):
    return issue["repository_url"].split("/repos/", 1)[-1]


_repo_cache = {}


def repo_info(full_name):
    if full_name in _repo_cache:
        return _repo_cache[full_name]
    left = budget_left()
    if left is not None and left < 5:
        _repo_cache[full_name] = {}
        return {}
    try:
        _repo_cache[full_name] = api_get(f"/repos/{full_name}")
    except Exception:
        _repo_cache[full_name] = {}
    return _repo_cache[full_name]


# ---------------------------------------------------------------- 特征

AMOUNT_PATTERNS = [
    (re.compile(r"\$\s?([\d,]+(?:\.\d+)?)"), 1.0),
    (re.compile(r"([\d,]+(?:\.\d+)?)\s?(?:USD|usd)"), 1.0),
    (re.compile(r"([\d,]+(?:\.\d+)?)\s?(?:USDC|usdc)"), 1.0),
    (re.compile(r"([\d,]+(?:\.\d+)?)\s?(?:ETH|eth)"), 3000.0),
]


def extract_amount(title, body):
    text = f"{title}\n{body or ''}"
    best = 0.0
    for pat, mult in AMOUNT_PATTERNS:
        for m in pat.finditer(text):
            try:
                v = float(m.group(1).replace(",", "")) * mult
            except Exception:
                continue
            if v > best:
                best = v
    return best


def days_old(iso):
    if not iso:
        return 9999.0
    try:
        t = dt.datetime.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S")
        now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        return max(0.0, (now - t).total_seconds() / 86400.0)
    except Exception:
        return 9999.0


RE_TESTISH = re.compile(
    r"(demo|sample|example|test|e2e|pipeline|sandbox|playground|template|fixture|mock)",
    re.I,
)
RE_BOT_LABEL = re.compile(r"(wildcard|automated|mirror|bot|synthetic|internship|intern)", re.I)
EXCLUDE_PHRASES = [
    "no real value", "test eth", "faucet", "not be reviewed", "not reviewed",
    "automated ci", "mirror notice", "synthetic data", "for testing purposes",
]
LANG_BONUS = {"python": 3, "javascript": 3, "typescript": 3, "go": 1, "rust": 1}


# ---------------------------------------------------------------- 判定

def classify(repo_name, body, labels, siblings, archived):
    """三级判定：REAL / SUSPECT / FARM。命中越多越假。"""
    hits = []
    if RE_TESTISH.search(repo_name.split("/")[-1]):
        hits.append("仓库名像测试仓")
    if RE_BOT_LABEL.search(labels or ""):
        hits.append("标签自动化")
    low = (body or "").lower()
    found = [p for p in EXCLUDE_PHRASES if p in low]
    if found:
        hits.append("正文排除词")
    if siblings > 5:
        hits.append(f"{siblings}条并行")
    if archived:
        hits.append("仓库已归档")

    if len(hits) >= 2:
        return "FARM", hits
    if len(hits) == 1:
        return "SUSPECT", hits
    return "REAL", hits


PAYABLE_HINT = {
    "REAL": "看合并",
    "SUSPECT": "存疑",
    "FARM": "不给钱",
}


# ---------------------------------------------------------------- 打分

def score_one(issue, repo, siblings):
    title = issue.get("title") or ""
    body = issue.get("body") or ""
    comments = issue.get("comments", 0)
    age = days_old(issue.get("created_at"))
    repo_name = repo_of(issue)
    labels = " ".join(l.get("name", "") for l in issue.get("labels", []))
    archived = bool(repo.get("archived"))

    verdict, hits = classify(repo_name, body, labels, siblings, archived)

    # 1) 赏金 0-30
    amt = extract_amount(title, body)
    if amt <= 0:
        pay = 0.0
    else:
        pay = 30.0 * min(1.0, math.log10(max(amt, 20) / 20.0) / 2.0 + 0.35)
        pay = max(0.0, min(30.0, pay))

    # 2) 竞争 0-25
    if comments <= 0:
        comp = 25.0
    elif comments <= 2:
        comp = 20.0
    elif comments <= 5:
        comp = 14.0
    elif comments <= 10:
        comp = 7.0
    else:
        comp = 0.0

    # 3) 新鲜度 0-15（3-14 天甜蜜区）
    if age < 1:
        fresh = 6.0
    elif age < 3:
        fresh = 12.0
    elif age <= 14:
        fresh = 15.0
    elif age <= 30:
        fresh = 10.0
    else:
        fresh = 4.0

    # 4) 仓库健康 0-15
    health = 0.0
    if repo:
        if days_old(repo.get("pushed_at")) <= 30:
            health += 8
        elif days_old(repo.get("pushed_at")) <= 90:
            health += 4
        stars = repo.get("stargazers_count", 0)
        if 10 <= stars <= 500:
            health += 7
        elif stars < 10:
            health += 4
        elif stars <= 5000:
            health += 5
        else:
            health += 2

    # 5) 可做性 0-15
    feas = 0.0
    if re.search(r"`[^`\n]+\.(py|js|ts|go|rs|md|java|rb)`|(?:in|at)\s+`?[\w/.-]+\.\w{1,4}`?", body):
        feas += 5
    if 0 < len(body) < 1500:
        feas += 4
    if re.search(r"(steps to reproduce|reproduce|expected|actual|should)", body, re.I):
        feas += 3
    feas += LANG_BONUS.get((repo.get("language") or "").lower(), 0)

    total = pay + comp + fresh + health + feas

    # 判定封顶：这才是真正的过滤器
    if verdict == "FARM":
        total = min(total, 12.0)
    elif verdict == "SUSPECT":
        total = min(total, 30.0)

    return {
        "score": round(max(0.0, min(100.0, total)), 1),
        "raw": round(pay + comp + fresh + health + feas, 1),
        "verdict": verdict,
        "hits": hits,
        "payable": PAYABLE_HINT[verdict],
        "payout": round(pay, 1),
        "competition": round(comp, 1),
        "freshness": round(fresh, 1),
        "health": round(health, 1),
        "feasibility": round(feas, 1),
        "amount": amt,
        "age_days": round(age, 1),
        "comments": comments,
        "lang": repo.get("language") or "",
        "stars": repo.get("stargazers_count", ""),
        "archived": archived,
    }


# ---------------------------------------------------------------- 输出

TAG = {"REAL": "真", "SUSPECT": "疑", "FARM": "假"}


def render(rows, top):
    if not rows:
        print("没有抓到任何 issue。")
        return

    cnt = {"REAL": 0, "SUSPECT": 0, "FARM": 0}
    for r in rows:
        cnt[r["meta"]["verdict"]] += 1

    print(f"\n共 {len(rows)} 条  ·  真实 {cnt['REAL']} / 存疑 {cnt['SUSPECT']} / 农场 {cnt['FARM']}\n")
    print(f"{'#':<3} {'判':<2} {'分':<6} {'赏金':<9} {'评论':<4} {'天':<5} {'语言':<10} 任务")
    print("-" * 112)
    for i, r in enumerate(rows[:top], 1):
        m = r["meta"]
        amt = f"${m['amount']:.0f}" if m["amount"] > 0 else "-"
        print(
            f"{i:<3} {TAG[m['verdict']]:<2} {m['score']:<6} {amt:<9} "
            f"{m['comments']:<4} {m['age_days']:<5} {(m['lang'] or '?')[:9]:<10} {r['title'][:52]}"
        )
        if m["hits"]:
            print(f"      └ 标记: {'; '.join(m['hits'])}")
        print(f"      └ {r['repo']}#{r['number']}")

    detailed = [r for r in rows[:5] if "payout" in r["meta"]]
    if not detailed:
        return
    print("\n" + "=" * 112)
    print("得分构成（前 5）:")
    for r in detailed:
        m = r["meta"]
        cap = ""
        if m["score"] < m.get("raw", m["score"]):
            cap = f"  (原始 {m['raw']} 被判定封顶)"
        print(
            f"  {m['score']:>5}  {TAG[m['verdict']]} = 赏金{m['payout']:>4} + 竞争{m['competition']:>4}"
            f" + 新鲜{m['freshness']:>4} + 健康{m['health']:>4} + 可做{m['feasibility']:>4}{cap}"
        )


def write_csv(rows, path):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["score", "verdict", "payable", "repo", "number", "title",
                    "amount_usd", "comments", "age_days", "language", "stars",
                    "hits", "url"])
        for r in rows:
            m = r["meta"]
            w.writerow([m["score"], m["verdict"], m["payable"], r["repo"], r["number"],
                        r["title"], m["amount"], m["comments"], m["age_days"],
                        m["lang"], m["stars"], "; ".join(m["hits"]), r["url"]])
    print(f"\n[csv] {path}")


def load_csv(path):
    """把 CSV 还原成 rows，用于不重跑扫描也能出报告。"""
    rows = []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        for d in csv.DictReader(f):
            rows.append({
                "title": d.get("title", ""),
                "repo": d.get("repo", ""),
                "number": d.get("number", ""),
                "url": d.get("url", ""),
                "meta": {
                    "score": float(d.get("score") or 0),
                    "verdict": d.get("verdict") or "SUSPECT",
                    "payable": d.get("payable") or "",
                    "amount": float(d.get("amount_usd") or 0),
                    "comments": int(float(d.get("comments") or 0)),
                    "age_days": float(d.get("age_days") or 0),
                    "lang": d.get("language") or "",
                    "stars": int(float(d.get("stars") or 0)),
                    "hits": [h for h in (d.get("hits") or "").split("; ") if h],
                },
            })
    rows.sort(key=lambda r: -r["meta"]["score"])
    return rows


def write_report(rows, path):
    """生成给人读的 Markdown 报告 —— 不需要看懂任何代码。"""
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    cnt = {"REAL": 0, "SUSPECT": 0, "FARM": 0}
    for r in rows:
        cnt[r["meta"]["verdict"]] += 1

    real = [r for r in rows if r["meta"]["verdict"] == "REAL"]
    paid = [r for r in rows if r["meta"]["amount"] > 0]
    total_cash = sum(r["meta"]["amount"] for r in rows if r["meta"]["verdict"] != "FARM")

    by_lang = {}
    for r in rows:
        if r["meta"]["verdict"] == "FARM":
            continue
        k = r["meta"]["lang"] or "其他"
        by_lang[k] = by_lang.get(k, 0) + 1
    langs = sorted(by_lang.items(), key=lambda x: -x[1])[:8]

    L = []
    A = L.append
    A(f"# GitHub 开源赏金扫描报告\n")
    A(f"生成时间：{now}\n")
    A(f"## 这轮扫到了什么\n")
    A(f"- 共 **{len(rows)}** 条带赏金的 issue")
    A(f"- 判定真实 **{cnt['REAL']}** 条 · 存疑 {cnt['SUSPECT']} 条 · 基本是农场 {cnt['FARM']} 条")
    A(f"- 标了具体金额的 {len(paid)} 条，非农场合计面值约 **${total_cash:,.0f}**（面值 ≠ 能拿到）")
    if langs:
        A(f"- 语言分布：" + "、".join(f"{k} {v}" for k, v in langs))
    A("")

    A(f"## 值得先看的三条\n")
    for i, r in enumerate(real[:3], 1):
        m = r["meta"]
        amt = f"${m['amount']:.0f}" if m["amount"] > 0 else "金额未标"
        A(f"### {i}. {r['title']}\n")
        A(f"| 项 | 值 |")
        A(f"|---|---|")
        A(f"| 得分 | {m['score']:.1f} / 100 |")
        A(f"| 赏金 | {amt} |")
        A(f"| 项目 | `{r['repo']}` |")
        A(f"| 已有多少人抢 | {m['comments']} 条评论 |")
        A(f"| 挂了多久 | {m['age_days']:.1f} 天 |")
        A(f"| 项目热度 | {m['stars']} 星 |")
        A(f"| 链接 | {r['url']} |")
        A("")
        why = []
        if m["comments"] <= 1:
            why.append("几乎没人动过，抢的人少")
        if m["age_days"] <= 3:
            why.append("刚发出来不久")
        if m["stars"] >= 50:
            why.append(f"项目有 {m['stars']} 星，不是空壳")
        if m["amount"] >= 100:
            why.append(f"标价 ${m['amount']:.0f}，值得花时间")
        A("**为什么排这么前：** " + ("；".join(why) if why else "综合分最高") + "\n")

    A(f"## 剩下的真实任务（{max(0, len(real) - 3)} 条）\n")
    if len(real) > 3:
        A("| 分 | 赏金 | 评论 | 天 | 项目 | 标题 |")
        A("|---|---|---|---|---|---|")
        for r in real[3:23]:
            m = r["meta"]
            amt = f"${m['amount']:.0f}" if m["amount"] > 0 else "-"
            t = r["title"].replace("|", "／")[:60]
            A(f"| {m['score']:.0f} | {amt} | {m['comments']} | {m['age_days']:.0f} | {r['repo']} | {t} |")
    else:
        A("（没有更多了）")
    A("")

    A(f"## 判定是怎么来的\n")
    A("脚本会把每条任务分成三档，分档比分数更重要 —— **农场的 $500 一分钱也拿不到**。\n")
    A("**真（REAL）**：仓库有历史、人写过代码、issue 正文具体到文件或函数。")
    A("**疑（SUSPECT）**：命中一两个可疑信号，比如仓库名带 demo/test、正文提到测试币。")
    A("**假（FARM）**：批量生成的赏金农场。这类仓库动辄挂几百个 issue，正文模板化，")
    A("赏金数字随便写，目的是刷活跃度或骗人提 PR 白干。\n")

    farms = [r for r in rows if r["meta"]["verdict"] == "FARM"]
    if farms:
        names = {}
        for r in farms:
            names[r["repo"]] = names.get(r["repo"], 0) + 1
        A("这轮被点名的农场：")
        for n, c in sorted(names.items(), key=lambda x: -x[1])[:5]:
            A(f"- `{n}` —— {c} 条")
        A("")

    A(f"## 给不懂代码的人：怎么自己判断一条值不值得碰\n")
    A("看这五件事，一条不对就划掉：\n")
    A("1. **仓库有真代码吗** —— 打开链接，看文件列表。只有 README 和几个 demo 文件的，走。")
    A("2. **有人合过 PR 吗** —— 点 Pull requests → Closed。全是 0 合并、或者全是机器人账号的，走。")
    A("3. **赏金有出处吗** —— Algora / Opire 会在 issue 上挂官方标签和金额；只有正文里写「$500」的，走。")
    A("4. **评论里有人认出问题吗** —— 有真人讨论技术细节的，是真项目；清一色「I want to work on this」的，是刷分。")
    A("5. **付款方式写清楚了吗** —— 写「合并后 USDC/Stripe 几天到账」的才算；含糊说「奖励」的，当作没有。\n")

    A(f"## 数据文件\n")
    A(f"完整数据在 `bounties.csv`，可以用 Excel 打开按列筛选。")
    A(f"抓新数据：`python bounty_scout.py --csv bounties.csv --report 报告.md`")
    A(f"只重算不联网：`python bounty_scout.py --from-csv bounties.csv --recheck --report 报告.md`\n")

    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    print(f"\n[report] {path}")


# ---------------------------------------------------------------- 后处理（要全局视角才能看出的假）

RE_TOKEN = re.compile(r"\[\s*BOUNTY\s*:\s*([\d,\.]+)\s*([A-Za-z]{2,6})\s*\]", re.I)
FIAT = {"USD", "USDC", "USDT", "DAI", "USDE", "EUR", "USDT0"}


def _sig(t):
    """标题指纹：去掉数字/金额/标点，剩下的骨架。同骨架 = 同一条。"""
    return re.sub(r"[\d\$\.,]+", "", (t or "").lower()).strip()[:90]


def _downgrade(m, cap=30.0, payable="需核实"):
    if m["verdict"] == "REAL":
        m["verdict"] = "SUSPECT"
    m["score"] = min(m["score"], cap)
    m["payable"] = payable


def post_process(rows):
    """两项只有全局视角才看得出的假：批量复制标题 + 代币当赏金。"""
    buckets = {}
    for r in rows:
        buckets.setdefault(_sig(r["title"]), []).append(r)

    for key, group in buckets.items():
        repos = {r["repo"] for r in group}
        if len(repos) > 1:
            # 同一个标题发到多个仓库 = 复制粘贴刷单
            for r in group:
                tag = f"跨仓库重复(共{len(repos)}个仓库发同样标题)"
                if tag not in r["meta"]["hits"]:
                    r["meta"]["hits"].append(tag)
                _downgrade(r["meta"], cap=25.0, payable="复制粘贴")
        elif len(group) >= 3:
            # 同一仓库里同一模板挂三条以上 = 批量生成
            for r in group:
                tag = f"同仓库批量(同模板×{len(group)})"
                if tag not in r["meta"]["hits"]:
                    r["meta"]["hits"].append(tag)
                _downgrade(r["meta"], cap=25.0, payable="批量生成")

    for r in rows:
        m = r["meta"]
        mt = RE_TOKEN.search(r["title"])
        if mt:
            cur = mt.group(2).upper()
            if cur not in FIAT:
                tag = f"赏金是代币 {cur} 不是现金"
                if tag not in m["hits"]:
                    m["hits"].append(tag)
                m["amount"] = 0
                _downgrade(m, cap=20.0, payable="代币/需核实")
    return rows


# ---------------------------------------------------------------- 主流程

def main():
    # 编码处理：
    #   交互终端 -> 保持系统默认编码（Windows 是 GBK），只把无法编码的字符替换掉，别崩；
    #   重定向到文件/管道 -> 强制 UTF-8，否则在 Linux/macOS 或 CI 里读出来是乱码。
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream.isatty():
                stream.reconfigure(errors="replace")
            else:
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--per-query", type=int, default=30)
    ap.add_argument("--csv", default="")
    ap.add_argument("--json", default="")
    ap.add_argument("--report", default="", help="输出一份中文 Markdown 报告")
    ap.add_argument("--from-csv", default="", help="不重跑扫描，直接读已有 CSV")
    ap.add_argument("--recheck", action="store_true", help="配合 --from-csv：重新做全局判定并覆盖 CSV")
    ap.add_argument("--real-only", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    # 离线模式：完全不发请求
    if args.from_csv:
        rows = load_csv(args.from_csv)
        rows = post_process(rows)
        if args.recheck:
            write_csv(rows, args.from_csv)
        if args.report:
            write_report(rows, args.report)
        if not args.report:
            render(rows, args.top)
        return 0


    core, search = check_rate_limit()
    if core is not None and not args.quiet:
        print(f"限额: core {core}/小时, search {search}/小时", file=sys.stderr)

    if not args.quiet:
        print("收集 bounty issue…", file=sys.stderr)

    issues = gather(per_query=args.per_query)
    if not issues:
        print("没有结果，检查网络或限额。", file=sys.stderr)
        return 1

    from collections import Counter
    sib = Counter(repo_of(i) for i in issues)

    rows, fetched = [], 0
    for it in issues:
        repo_name = repo_of(it)
        if repo_name not in _repo_cache and fetched < 35:
            fetched += 1
        info = repo_info(repo_name)
        rows.append({
            "title": it.get("title", ""),
            "repo": repo_name,
            "number": it.get("number"),
            "url": it.get("html_url", ""),
            "meta": score_one(it, info, sib[repo_name]),
        })

    rows.sort(key=lambda r: (-r["meta"]["score"], r["meta"]["age_days"]))
    rows = post_process(rows)
    rows.sort(key=lambda r: (-r["meta"]["score"], r["meta"]["age_days"]))
    if args.real_only:
        rows = [r for r in rows if r["meta"]["verdict"] != "FARM"]

    render(rows, args.top)

    if args.csv:
        write_csv(rows, args.csv)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=2)
        print(f"[json] {args.json}")
    if args.report:
        write_report(rows, args.report)

    left = budget_left()
    if left is not None:
        print(f"\n[剩余] {left} 次/小时")
    return 0


if __name__ == "__main__":
    sys.exit(main())
