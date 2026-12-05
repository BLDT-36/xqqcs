#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bounty_scout.py — GitHub 开源赏金任务打分器

思路：不是「找到 bounty」，而是「算出哪个 bounty 值得花两小时」。
六维打分（赏金/竞争/新鲜/仓库/可做性/付款历史）+ 三级判定（真实/存疑/农场）。
判定的意义大于分数：农场任务就算写着 $500 也不会付；
付过钱的项目里写着 $10 的，才是能拿到的 $10。

用法:
    python bounty_scout.py                 # 默认跑，输出 Top 15
    python bounty_scout.py --top 25        # 看前 25
    python bounty_scout.py --csv out.csv   # 全量导出
    python bounty_scout.py --real-only     # 只看判定为真实的
    python bounty_scout.py --no-history    # 跳过付款历史补查（省请求）

环境变量:
    GITHUB_TOKEN / GH_TOKEN   放一个 token，额度从 60/小时 变 5000/小时
    HTTPS_PROXY               有代理就填，脚本会自动走

依赖: 仅标准库。
"""

import argparse
import csv
import datetime as dt
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"

# 有 token 就用 token：未认证 60 次/小时，认证后 5000 次/小时 —— 差 80 倍。
# 只读公开数据时 token 不谈权限，纯粹是额度。
# 支持 GITHUB_TOKEN / GH_TOKEN 两种写法（gh CLI 用的是后者）。
def _gh_token():
    """从已登录的 gh CLI 借 token。

    本机常见情况：token 存在系统钥匙串里，环境变量是空的。只认环境变量的话，
    付款历史和合并率这两个最值钱的维度会静默失效 —— 输出里只留一行提示，
    分数照常给中性分，看起来一切正常。这个坑踩过一次，所以才在这里兜底。
    """
    try:
        out = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True, text=True, timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        tok = (out.stdout or "").strip()
        return tok if out.returncode == 0 and len(tok) >= 20 else ""
    except Exception:
        return ""


_TOKEN = (
    os.environ.get("GITHUB_TOKEN")
    or os.environ.get("GH_TOKEN")
    or _gh_token()
    or ""
)

UA = {
    "User-Agent": "bounty-scout/1.1 (+local)",
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}
if _TOKEN:
    UA["Authorization"] = f"Bearer {_TOKEN}"

_remaining = None


def _windows_proxy():
    """Read the per-user proxy out of the registry.

    Windows keeps the system proxy in
    HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings, not in
    the environment, so `urllib` on Windows silently goes direct even while the
    browser works fine.  Measured on one machine: direct to github.com answered
    1 time out of 10, while the same host through the configured proxy answered
    8 out of 8 - the code looked flaky, the network was not.

    Read-only, and any failure just means "no proxy", which is what the caller
    already handles.
    """
    if os.name != "nt":
        return ""
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        try:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
        finally:
            winreg.CloseKey(key)
    except Exception:
        return ""
    if not enabled or not server:
        return ""
    server = str(server).strip()
    # "host:port" is the common shape; "http=h:p;https=h:p" is the other one
    if "=" in server:
        parts = dict(p.split("=", 1) for p in server.split(";") if "=" in p)
        server = parts.get("https") or parts.get("http") or ""
        if not server:
            return ""
    return "http://" + server if "://" not in server else server


def _proxy_opener():
    """有系统代理就走代理。requests 会自动读环境变量，urllib 不会，得手动挂。"""
    proxy = (os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
             or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
             or _windows_proxy())
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


OPENER = _proxy_opener()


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
            with OPENER.open(req, timeout=25) as r:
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


GQL = "https://api.github.com/graphql"


def graphql(query, variables=None, retries=2):
    """GraphQL 查询。没 token 直接抛异常 —— 匿名访问 graphql 是 401。

    只在 api_get 之外单开一个通道，是因为它和 REST 共用额度池里的不同桶：
    REST search 30/分钟（扫描时一眨眼就没了），GraphQL 5000/小时。
    """
    if not _TOKEN:
        raise RuntimeError("graphql requires a token")
    body = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                GQL, data=body, headers=dict(UA, **{"Content-Type": "application/json"})
            )
            with OPENER.open(req, timeout=25) as r:
                raw = r.read().decode("utf-8", "replace")
            data = json.loads(raw)
            if data.get("errors"):
                raise RuntimeError(f"graphql: {data['errors'][0].get('message', 'error')}")
            return data.get("data") or {}
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (403, 429) and attempt < retries:
                time.sleep(5 * (attempt + 1))
                continue
            raise
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            raise
    raise last_err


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
    dropped = 0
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
            if not looks_like_bounty(it):
                dropped += 1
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
    if dropped:
        print(f"  [剔除] {dropped} 条只是提到 bounty，不是赏金任务", file=sys.stderr)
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


# ---------------------------------------------------------------- 付钱历史
#
# 这是整套打分里最难伪造的一维。
#
# 「挂着 $500 赏金」谁都会写；「过去真的关掉过 40 个赏金 issue，其中 37 个是
# 维护者关的」伪造不了 —— 那需要真的干活、真的付钱。
#
# 判据用的是 issue 的 state_reason **加上关闭者是谁**：
#   completed   = 事情做完了 —— 但任何有权限的人都能选这个原因
#   not_planned = 被拒了 / 不做了（不给钱，或者问题本身不成立）
#   closed_by   = 谁按的关闭键
#
# 只数 state_reason 会被一个很简单的动作骗过去：自己把写不下去的 issue 标成
# completed 关掉。实测 bad-antics/lateralus-lang 就是这么干的 ——
# 15 条关闭全部由作者自己关，按 state_reason 算它是 7/15「已兑现」，
# 于是它排进了前五名，跟真付钱的仓库并排。
# 对照 paraspell/xcm-tools（真发 USDC）：27 条由维护者 dudo50 关闭。
#
# 所以「兑现」只算：**关闭者不是作者本人** 且 state_reason == completed。

_RE_BOUNTY_LABEL = re.compile(r"bounty|reward|\bpaid\b|💎|💰", re.I)

# 有些仓库不用标签、而是把赏金写在标题里（`[bounty] ...`）。
# 实测 bad-antics/lateralus-lang：按标签查 closed = 0，按标题查 closed = 15 —— 同一个仓库，
# 差了一个量级。只认标签会把这类项目整批判成「无成交记录」。
TITLE_BOUNTY = "__title__"
# 标题式赏金的写法比想的多。一开始只认 `[bounty]` / `[赏金]` 这两个字面量，
# 于是 `[Bug Bounty] …`、`[Maths Bounty] …`、`[API Integration Bounty] …`
# 全被当成「没有赏金」→ 查不到付款历史 → 拿 9 分中性分 → 排到前面。
# 实测 Ayush441-python/AUREN 前四名就是这么来的。
# 现在的规则：方括号里**任意位置**出现 bounty / 赏金就算，
# 但要求括号前不是单词字符（避免 `[BugBountyTracker]` 这种代码标识符被误捕）。
_RE_TITLE_BOUNTY = re.compile(r"(?:^|[^A-Za-z0-9_])[\[(][^\])]*?(?:bounty|赏金)", re.I)

# 「赏金」写明是 0 元 —— 这不是少，是没有。
# 实测 EliCunninghamDev/haiku-core#1：标题 `[BOUNTY] ... (Reward: $0.00 USDC)`，
# 标签是 bounty + usdc + **0-usdc**，正文表格里写「Escrow: Not funded」。
# 它挂着 bounty 标签、方括号写着 BOUNTY，于是一路通过所有关卡，拿了 50.4 分。
_RE_ZERO_REWARD = re.compile(
    r"(?:reward|bounty|prize|payout|amount)\s*[:：]?\s*(?:US)?\$?\s*0(?:\.0+)?(?![\d.])\s*(?:USDC|USDT|USD)?",
    re.I,
)


_pay_cache = {}


def bounty_label_of(labels, title=""):
    """找出这条 issue 是靠什么标记赏金的：标签名 / TITLE_BOUNTY / None。

    只有认得出来才去查历史 —— 宁可这维给中性分，也不拿无关标签凑数。
    标签优先（更精确），标签里认不出再看标题。
    """
    for name in labels or []:
        if _RE_BOUNTY_LABEL.search(name or ""):
            return name
    if _RE_TITLE_BOUNTY.search(title or ""):
        return TITLE_BOUNTY
    return None


def looks_like_bounty(issue):
    """这条 issue 到底是不是「发钱的活」。

    搜索 `bounty in:title` 会把所有标题里出现 bounty 的东西都带回来，
    包括：Minecraft 游戏里的「赏金甲」装备（Bounty armor）、
    招人页（只招人不发钱）、以及纯玩法讨论。

    判据只有两条，命中一条就算：
      1. 有 bounty 类标签（bounty / 💎 Bounty / Bug bounty 💰 ...）
      2. 标题或正文里真的写了金额（$50 / 200 USDC ...）

    实测 AlfGoto/Rune#405-408：标题 "Bounty armor: Legendary pieces"、
    标签只有 wayfinder:task + afk、正文零金额 —— 四条全被旧版搜回来，
    还排进了第 10-13 名。它不是赏金任务，它是游戏里的一件装备。
    """
    labels = [l.get("name", "") for l in issue.get("labels", [])]
    title = issue.get("title") or ""
    body = issue.get("body") or ""
    amt = extract_amount(title, body)
    # 写着「Reward: $0.00」的不是赏金，是招募，或者是有人把模板抄错了。
    # 判据要求同时满足两条：①确实出现零金额写法 ②别处也没有正数
    # —— 只凭第一条会把「预算 $0 起，最高 $500」这种真活误杀。
    if amt <= 0 and (_RE_ZERO_REWARD.search(title)
                     or _RE_ZERO_REWARD.search(body[:1200])):
        return False
    if bounty_label_of(labels, title):
        return True
    return amt > 0


def pay_score(open_n, maintainer_completed, maintainer_rejected, self_closed):
    """纯函数：把四个计数变成一个 0-20 的分数。不联网，便于测试。

    maintainer_* 只统计「不是作者本人关的」，self_closed 是作者自己关的。

    为什么要区分谁关的：`reason:completed` 是**任何有权限的人都能选的**，
    作者自己把写不下去的 issue 标成 completed 关掉，和真实打款在 API 上长得一样。
    实测 bad-antics/lateralus-lang：15 条关闭全部由作者自己关，
    但按 state_reason 算它是 7/15「已兑现」，排进了前五名。
    对照 paraspell/xcm-tools：27 条由维护者 dudo50 关闭 —— 那才叫证据。

    - 完全没有历史记录（新仓库）      -> 中性 9 分，不奖不罚
    - 维护者关的、completed 占多数    -> 满分区间
    - 全部由作者自己关                -> 强负面信号，比「没有历史」还低
    """
    decided = maintainer_completed + maintainer_rejected

    if decided == 0:
        if self_closed >= 3:
            # 关掉的全都自己关的：没人确认过钱真的到过谁手上。
            # 这比「查不到历史」更糟 —— 后者是不知道，这里是知道了但没有兑现证据。
            return 2.5, f"{self_closed} 条全自关"
        if self_closed > 0:
            return 6.0, f"{self_closed} 条自关"
        if open_n == 0:
            # 连 open 都没有：bounty 标记存在但从来没用过，没什么可说的
            return 9.0, "无历史"
        # 新开了 issue 但还没关过任何一个 -> 只能说是「未知」
        return 9.0, "无成交记录"

    # 分母要算上自关的。只看维护者关的那部分会得出很荒唐的结论：
    # 实测 riteshbonthalakoti/HELPDESK.AI 是 29 条维护者确认 + 71 条自关，
    # 只按 29/29 算它是满分 20 —— 那 71 条「开了又自己关」被当成不存在了。
    # 真正该问的是：所有关掉的 issue 里，有多大比例是维护者认的。
    total_touch = decided + self_closed
    rate = maintainer_completed / total_touch

    # 基准分跟着成交率走：0% -> 1.5 分，100% -> 20 分
    base = 1.5 + 18.5 * rate

    # 样本太少时朝中性收拢，避免「1 个关了就满分」的假信号
    confidence = min(1.0, total_touch / 8.0)
    score = 9.0 + (base - 9.0) * confidence

    # 堆积：开着的一堆却几乎不关，说明在拿赏金当广告位
    if open_n >= 10 and rate < 0.3:
        score *= 0.6

    note = f"{maintainer_completed}/{total_touch} 维护者确认"
    return max(0.0, min(20.0, score)), note


# GraphQL 只在有 token 时可用（匿名访问 graphql 直接 401）。
# 好处有两个：①不吃 search 额度（30/分钟太紧），走 graphql 的 5000/小时；
# ②一次请求同时拿 open 数和「谁关的」，REST 拿不到 closed_by。
_GQL_SEARCH = """
query($o:String!,$c:String!){
  open: search(query:$o, type:ISSUE, first:1){ issueCount }
  closed: search(query:$c, type:ISSUE, first:100){
    issueCount
    nodes{
      ... on Issue{
        number stateReason closedAt
        author{login}
        timelineItems(itemTypes:[CLOSED_EVENT], last:1){
          nodes{ ... on ClosedEvent{ actor{login} } }
        }
      }
    }
  }
}
"""

# 大于 100 就说明样本被截断了 —— 打分会失真，但至少方向对。
_GQL_CLOSED_CAP = 100

# 复核用：最近 DRY_DAYS 天内关掉的赏金里，有没有维护者确认的成交。
# 只要「有」，就说明这个项目还在付钱；不需要知道具体是哪天。
_GQL_RECENT = """
query($q:String!){
  search(query:$q, type:ISSUE, first:30){
    issueCount
    nodes{
      ... on Issue{
        number stateReason closedAt
        author{login}
        timelineItems(itemTypes:[CLOSED_EVENT], last:1){
          nodes{ ... on ClosedEvent{ actor{login} } }
        }
      }
    }
  }
}
"""

# 第二张图：这个仓库**最后一次付钱**是什么时候。
#
# 为什么不能只看「过去付过钱」：那是累计量，一个两年前火过的项目累计数字永远好看。
# 实测 hyperlane-xyz/hyperlane-monorepo：维护者亲手关过 18 条 completed bounty（真付过），
# 但**最后一次是 249 天前**；同期它的 issue 队列非常活跃（1.5 天前还在关 issue），
# 只是关的都是普通 issue，赏金 issue 一条都不碰 —— 49 条开着，2026 年零维护者回复。
#
# 对照同一批数据：
#   paraspell/xcm-tools         94 条维护者确认，最后一次 5 天前   -> 活着
#   FreezingMoon/AncientBeast    9 条维护者确认，最后一次 4 天前   -> 活着（但付自家代币）
#   riteshbonthalakoti/HELPDESK 29 条维护者确认，最后一次 176 天前 -> 停了
#   hyperlane-xyz/*             18 条维护者确认，最后一次 249 天前 -> 停了
#
# 所以判据是「最近一次维护者确认成交距今多久」，不是「累计多少条」。
# 这个数不需要额外请求 —— pay_history 已经在翻关闭记录了，顺手就能算出来。
#
# 超过这个天数没有新的成交，就认为这个项目的赏金已经停了。
# 120 天：四个月。低于这个数可能是维护者忙、在攒批次、等审计；
# 超过四个月没有任何一条被确认，就不该指望下一个 PR 会遇到活人。
DRY_DAYS = 120


# ---- 合并率：比付款历史更根本的一维 ----
#
# 一个付钱的项目，至少得先把代码合进去。合并率是个**伪造不了**的数：
# 你不能假装合并了 PR。而它跟「有没有赏金标签」完全无关 ——
# 不管项目用不用 bounty 标签，都有 PR 记录。
#
# 实测 12 个仓库（2026-11-29，`_dbg_pr.py`），两类之间**没有重叠**：
#
#   真付钱          总 PR   已合   合并率
#   MisakaNet        2989   2355   78.8%
#   hyperlane        7747   6029   77.8%
#   paraspell        1694   1296   76.5%
#   HELPDESK.AI      1774   1324   74.6%
#   AncientBeast     1131    750   66.3%
#   hanzoai/cloud      70     40   57.1%
#
#   假项目          总 PR   已合   合并率
#   lateralus-lang    609     17    2.8%   （283 条 open bounty，15 条关闭全是自关）
#   AUREN             281      1    0.4%   （179 条 issue 挂 [Bug Bounty]，281 个 PR 全没合）
#   oss-hunter        201      0    0.0%
#   SecureBananaLabs 8040      0    0.0%
#   madin-ll           14      0    0.0%
#
# 真项目最低 57%，假项目最高 2.8%，中间 54 个百分点的空白带。
# 所以阈值取 20%：低于它的，几乎不可能是在真的往下合并代码。
#
# 成本：每个仓库 2 次 GraphQL（总数 + 已合数），比付款历史还便宜。
MERGE_FLOOR = 0.20      # 合并率低于这个就认为不干活
MERGE_SAMPLE = 200      # 总 PR 少于这个数时样本太薄，只轻判
# 仓库多久没推代码就算凉了。45 天是宽松线：真在发赏金的项目都在 10 天内。
STALE_DAYS = 45

_merge_cache = {}

_GQL_COUNT = """
query($a:String!,$b:String!){
  total:  search(query:$a, type:ISSUE, first:1){ issueCount }
  merged: search(query:$b, type:ISSUE, first:1){ issueCount }
}
"""


def merge_health(repo_name):
    """查一个仓库的 PR 合并率。返回 {"total","merged","rate","ok"}。

    ok=False 表示没查到（无 token / 网络 / 额度），打分时按未知处理。
    """
    if repo_name in _merge_cache:
        return _merge_cache[repo_name]

    empty = {"total": 0, "merged": 0, "rate": None, "ok": False}
    try:
        d = graphql(_GQL_COUNT, {"a": f"repo:{repo_name} type:pr",
                                 "b": f"repo:{repo_name} type:pr is:merged"})
        total = int(d["total"]["issueCount"])
        merged = int(d["merged"]["issueCount"])
    except Exception as e:
        print(f"  [合并率] {repo_name}: {type(e).__name__}", file=sys.stderr)
        _merge_cache[repo_name] = empty
        return empty

    res = {"total": total, "merged": merged,
           "rate": (merged / total) if total else None, "ok": True}
    _merge_cache[repo_name] = res
    return res



def pay_history(repo_name, label):
    """查一个仓库的赏金兑现历史。一次 GraphQL 请求，带缓存。

    返回 {"open","maint_completed","maint_rejected","self_closed","ok","capped","last_paid_days"}
    ok=False 表示这次没查到（无 token / 额度 / 网络 / GraphQL 报错），
    打分时按「无数据」处理 —— 宁可不知道，也不要拿猜当成查过。

    last_paid_days：最近一次「维护者亲手关的 completed」距今几天，没付过就是 None。
    这个数不需要额外请求，翻关闭记录时顺手算出来 —— 见 DRY_DAYS 那段注释。
    """
    key = (repo_name, label)
    if key in _pay_cache:
        return _pay_cache[key]

    empty = {"open": 0, "maint_completed": 0, "maint_rejected": 0,
             "self_closed": 0, "ok": False, "capped": False,
             "last_paid_days": None}
    if not label:
        _pay_cache[key] = empty
        return empty

    # 标题式赏金不能拼 label: 查询 —— GitHub 会把 "__title__" 当成一个字面标签名，
    # 查询照常返回 200、issueCount 恒为 0，是那种「不报错但也没查对」的静默失效。
    if label == TITLE_BOUNTY:
        base = f"repo:{repo_name} type:issue bounty in:title"
    else:
        esc = label.replace('"', '\\"')
        base = f'repo:{repo_name} label:"{esc}" type:issue'

    try:
        data = graphql(_GQL_SEARCH, {"o": f"{base} state:open", "c": f"{base} state:closed sort:updated-desc"})
        opened = int(data["open"]["issueCount"])
        closed = data["closed"]
        total_closed = int(closed["issueCount"])
        mc = mr = sc = 0
        last_paid = None
        for node in closed.get("nodes") or []:
            closer = None
            tl = (node.get("timelineItems") or {}).get("nodes") or []
            if tl:
                closer = ((tl[0] or {}).get("actor") or {}).get("login")
            author = ((node.get("author") or {}).get("login"))
            if closer and author and closer != author:
                if node.get("stateReason") == "COMPLETED":
                    mc += 1
                    # 顺手记下最近一次真成交距今多久 —— 这是判断「还活着吗」的唯一硬指标
                    closed_at = node.get("closedAt")
                    if closed_at:
                        d = days_old(closed_at)
                        if last_paid is None or d < last_paid:
                            last_paid = d
                else:
                    mr += 1
            else:
                sc += 1
    except Exception as e:
        print(f"  [付款历史] {repo_name}: {type(e).__name__}", file=sys.stderr)
        _pay_cache[key] = empty
        return empty

    res = {"open": opened, "maint_completed": mc, "maint_rejected": mr,
           "self_closed": sc, "ok": True,
           "capped": total_closed > _GQL_CLOSED_CAP,
           "last_paid_days": last_paid}

    # 样本可能骗人，所以要复核一次。
    #
    # 翻的是「前 100 条关闭记录」，而 GitHub 默认按相关度排，不保证按关闭时间。
    # 一个活跃仓库一个月关几十条 issue，三个月前那笔成交就被挤到 100 条之外了，
    # 于是「最后一次 5 天前」被算成「最后一次 200 天前」—— 一个活项目被判死。
    #
    # 只在采样显示「停了」时才多问一次，而且问的是**有无**，不是次数：
    # 用 closed:>=日期 限定窗口，数是 0 就是真没有。
    # 多数仓库走不到这一步，所以不会给正常扫描加多少请求。
    if last_paid is None or last_paid > DRY_DAYS:
        cutoff = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
                  - dt.timedelta(days=DRY_DAYS)).strftime("%Y-%m-%d")
        try:
            chk = graphql(_GQL_RECENT, {"q": f"{base} state:closed closed:>={cutoff}"})
            if int(chk["search"]["issueCount"]) > 0:
                # 窗口内确实有关闭记录，但还是得确认是维护者关的
                fresh_paid = False
                for node in chk["search"].get("nodes") or []:
                    closer = None
                    tl = (node.get("timelineItems") or {}).get("nodes") or []
                    if tl:
                        closer = ((tl[0] or {}).get("actor") or {}).get("login")
                    author = ((node.get("author") or {}).get("login"))
                    if (closer and author and closer != author
                            and node.get("stateReason") == "COMPLETED"):
                        fresh_paid = True
                        break
                if fresh_paid:
                    # 只知道「窗口内有」，具体几天前不知道 —— 按窗口边界给个上界，
                    # 够用：打分只关心「是不是还在 DRY_DAYS 之内」。
                    res["last_paid_days"] = float(DRY_DAYS)
                    res["last_paid_rough"] = True
        except Exception as e:
            print(f"  [复核] {repo_name}: {type(e).__name__}", file=sys.stderr)

    _pay_cache[key] = res
    return res


# ---------------------------------------------------------------- 特征

AMOUNT_PATTERNS = [
    (re.compile(r"\$\s?([\d,]+(?:\.\d+)?)"), 1.0),
    (re.compile(r"([\d,]+(?:\.\d+)?)\s?(?:USD|usd)"), 1.0),
    (re.compile(r"([\d,]+(?:\.\d+)?)\s?(?:USDC|usdc)"), 1.0),
    (re.compile(r"([\d,]+(?:\.\d+)?)\s?(?:ETH|eth)"), 3000.0),
]

# 正文里的钱不一定是赏金。真实踩过的坑：
#   "30d ADV `$45,448,665,121`" —— 这是市场深度
#   "17 misrouted legs ($258,170 notional)" —— 这是错单金额
# 两个都被当成了赏金，一条 $45 亿、一条 $25 万。
# 所以正文里的金额必须挨着「这是报酬」的词才认。
PAY_WORDS = re.compile(
    # `worker price` 是镜像看板帖的固定写法（gofrantic 往 GitHub 镜像时就是这一句），
    # 不加的话正文只有 "Worker price: $40" 的帖子会被当成「没写金额」。
    r"worker\s*price|bounty|reward|payout|prize|grant|compensat|stipend|we pay|paid|支付|赏金|报酬",
    re.I,
)
PAY_WINDOW = 90          # 关键词要在金额前后这么多字符内
MAX_SANE_BOUNTY = 50000  # 单条赏金的上限：没有真实项目挂得比这还高

# 低于这个数就不是「小赏金」，是「没写赏金」的噪声版本。
#
# 撞上这个的是一条真实数据：PhanKhoa95/oss-bot-trap-benchmark 挂了五条
# `Status: Remaining` 的活，正文写 `Reward: $0.035` 到 `$0.05` —— 三分半到五分钱。
# 仓库名本身就是「机器人陷阱基准测试」：它测的就是会不会有 agent 去追这种数字。
#
# 旧算法里 `max(amt, 20)` 把它们抬到 $20 的档位，统一拿 8.8 分，
# 于是这五条排进前六名 —— 而全轮唯一一条真钱（$10）已经交付了。
# 也就是说：代码「有金额就给分」这个设计，被「金额小到不是钱」绕过去了。
MIN_BOUNTY_USD = 1.0



def _amounts(text):
    """按 pattern 抽出 (数值, 位置区间)，不判断上下文。"""
    for pat, mult in AMOUNT_PATTERNS:
        for m in pat.finditer(text):
            try:
                v = float(m.group(1).replace(",", "")) * mult
            except Exception:
                continue
            yield v, m.start(), m.end()


def _best_amount(text, require_pay_context):
    best = 0.0
    for v, s, e in _amounts(text):
        if v > MAX_SANE_BOUNTY:
            continue
        if require_pay_context:
            near = text[max(0, s - PAY_WINDOW): e + PAY_WINDOW]
            if not PAY_WORDS.search(near):
                continue
        if v > best:
            best = v
    return best


def extract_amount(title, body):
    """找出这条 issue 的赏金。

    顺序很重要：
      1. 先只看标题 —— 标题里的金额几乎总是赏金本身
      2. 标题没有，才去正文找，且要求金额挨着「bounty/reward/we pay」
      3. 都没有就是 0（宁可不写，也不要瞎猜一个 $450 亿）
    """
    amt = _best_amount(title or "", require_pay_context=False)
    if amt > 0:
        return amt
    return _best_amount(body or "", require_pay_context=True)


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
    r"(demo|sample|example|test|e2e|pipeline|sandbox|playground|template|fixture|mock)"
    # 名字里带 bounty 的工具仓（bounty-scout / bounty-bot / bounty-watch / bounty-hunter）
    # 本身就是「找赏金」的工具，不是发赏金的甲方。
    # 实测 ariahendrawan-sudo/project-a 每周自动发一篇《Bounty Scout — 日期》，
    # 15 个 PR 合了 2 个，59 天没动，0 star —— 却排在第 1 名。
    r"|(?:bounty|bug)[-_.]?(?:scout|bot|watch|hunter|radar|finder|tracker)",
    re.I,
)
# 从 issue 标签里挑出的 bounty 类标签才去查历史。
# 注意 intern 不在里面：Algora 的 [Intern] 任务是真实赏金（只是面向新人），
# 把它排除会把一整类能做的活筛掉。
RE_BOT_LABEL = re.compile(r"(wildcard|automated|mirror|synthetic)", re.I)
# 但「没写金额」的 bounty 要单独降一档 —— 详见 score_one 里的 amount_gate。
EXCLUDE_PHRASES = [
    "no real value", "test eth", "faucet", "not be reviewed", "not reviewed",
    "automated ci", "mirror notice", "synthetic data", "for testing purposes",
]
LANG_BONUS = {"python": 3, "javascript": 3, "typescript": 3, "go": 1, "rust": 1}


# 连金额都不写的「赏金」，通常是在招人干活而不是在付钱。
# 实测 hanzoai/* 的 [Intern] 系列：label 只有 bounty+intern，正文是 onboarding
# 指南 + 一个 hanzo.ai/bounty 的首页链接，从头到尾没写一个数字。
# 它们靠「0 评论 + 刚发 + 仓库活跃」白拿 53 分，挤掉了真正标了价的活。
# 处理办法不是把它们判成农场（它们确实在招人，只是不付钱给做任务的人），
# 而是给整类加一个排序前缀，让「写了金额」的永远排在它们前面。
AMOUNT_GATE_CAP = 45.0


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


# ---------------------------------------------------------------- 看板镜像帖
#
# 有一类 issue 的「open」是假的：它们是别的平台往 GitHub 镜像的看板帖，
# 真实状态写在正文里，GitHub 上永远是 open —— 帖子的作用是存档，不是派活。
#
# 实测 auscaster/frantic-board#615（$10、1309 星、挂了 2.6 天、只有 1 条评论）：
# 正文写着 `Slots: 1 (filled)` 和 `Status: delivered`，作者是 github-actions[bot]。
# 它是我那轮扫描的第 1 名 —— 也是唯一一条「有真钱」的活。
# 看标签和 open 状态都会判它可接，只有读正文才知道它早就交付了。
#
# 这一条比「分数低」严重：不是排后面，是根本没有这条活。

RE_BOARD_SLOTS = re.compile(r"slots?\s*:\s*\d+\s*\(([a-z]+)\)", re.I)
RE_BOARD_STATUS = re.compile(r"^\s*status\s*:\s*([a-z]+)", re.I | re.M)
# 先确认这是看板帖，才去信 `Status:` 那一行。
# 否则普通 issue 正文里一句「Status: closed」会被误读成这条活已关闭。
RE_BOARD_MARK = re.compile(r"worker price|funding receipt|claim\s*:\s*https?://", re.I)
BOARD_TAKEN = {"filled", "delivered", "paid", "closed", "cancelled", "canceled"}


def board_availability(body):
    """这条镜像帖的活还在不在。返回 (是否已不可接, 说明)。

    `Status: remaining` / `Slots: 2 (open)` 都算还在 —— 那是陷阱仓库那五条的写法，
    它们的问题不是「已交付」，是「金额小到不是钱」，由 MIN_BOUNTY_USD 处理。
    """
    text = body or ""
    m = RE_BOARD_SLOTS.search(text)
    if m and m.group(1).lower() in BOARD_TAKEN:
        return True, f"名额已满（slots {m.group(1)}）"
    if RE_BOARD_MARK.search(text):
        m = RE_BOARD_STATUS.search(text)
        if m and m.group(1).lower() in BOARD_TAKEN:
            return True, f"已交付/已关闭（status {m.group(1)}）"
    return False, None


# ---------------------------------------------------------------- 打分

def score_one(issue, repo, siblings, payout=None, merge=None):
    """六维打分，满分 100。

        赏金 0-25 / 竞争 0-20 / 新鲜 0-12 / 仓库健康 0-12 / 可做性 0-11 / 付款历史 0-20

    payout 传 None 表示这次拿不到付款历史（离线、额度用尽），那一维给中性分，
    不奖不罚 —— 宁可不知道，也不要拿「猜」当成「查过」。

    merge 传 None 同理（拿不到合并率）。传 dict 时是 merge_health() 的返回值。

    """
    title = issue.get("title") or ""
    body = issue.get("body") or ""
    comments = issue.get("comments", 0)
    age = days_old(issue.get("created_at"))
    repo_name = repo_of(issue)
    labels = " ".join(l.get("name", "") for l in issue.get("labels", []))
    archived = bool(repo.get("archived"))

    verdict, hits = classify(repo_name, body, labels, siblings, archived)

    # 先算两件「足以单独否定这条活」的事，再打分。
    # 它们不看赏金写得多漂亮，因为这两件事恰恰是赏金的兑现通道：
    # 代码不合进去、或者仓库本身已经凉了，钱再多也轮不到你。
    merge_rate = None
    merge_note = "未查"
    if merge is not None and merge.get("ok"):
        merge_rate = merge.get("rate")
        mt, mm = merge.get("total", 0), merge.get("merged", 0)
        merge_note = "没有 PR" if merge_rate is None else f"{mm}/{mt}"

    merge_dead = (merge_rate is not None and merge_rate < MERGE_FLOOR
                  and merge.get("total", 0) >= MERGE_SAMPLE)

    # 仓库多久没推过代码。45 天是个宽松的线：真在发赏金的项目都是个位数天。
    # 实测判错的几条：WillSmithTE/qdrant-qdrant 173 天、tine1117/oss-hunter-livefire 166 天、
    # ariahendrawan-sudo/project-a 59 天 —— 而真项目 paraspell 3 天、HELPDESK 7 天。
    repo_days = days_old(repo.get("pushed_at")) if repo else None
    stale = repo_days is not None and repo_days > STALE_DAYS

    # 这两条以前只压分不改判定，于是它们照样顶着「真实」的牌子排在前面。
    # 判定是给人看的第一眼信息，分数是第二眼 —— 第一眼错了，后面再准也没用。
    if merge_dead:
        verdict = "SUSPECT"
        hits.append(f"PR 几乎不合并（{merge_note}）")
    if stale:
        if verdict == "REAL":
            verdict = "SUSPECT"
        hits.append(f"仓库 {int(repo_days)} 天没动")

    # 镜像帖：正文说名额满了或已经交付，那这条活就不存在了。
    # 它和「仓库凉了」不同 —— 仓库可能非常健康，只是这一条被别人做完了。
    taken, board_note = board_availability(body)
    if taken:
        if verdict == "REAL":
            verdict = "SUSPECT"
        hits.append(board_note)

    # 1) 赏金 0-25
    amt = extract_amount(title, body)
    if amt < MIN_BOUNTY_USD:
        # 不只是「没写金额」，还包括「写了但小到不是钱」。
        # 后者更危险：它带着一个数字，看起来比没写金额更可信，
        # 却同样一分钱也换不到。
        pay = 0.0
        if amt > 0:
            hits.append(f"标价 ${amt:g}，低于 ${MIN_BOUNTY_USD:g} 不算工钱")
    else:
        pay = 25.0 * min(1.0, math.log10(max(amt, 20) / 20.0) / 2.0 + 0.35)
        pay = max(0.0, min(25.0, pay))

    # 2) 竞争 0-20
    if comments <= 0:
        comp = 20.0
    elif comments <= 2:
        comp = 16.0
    elif comments <= 5:
        comp = 11.0
    elif comments <= 10:
        comp = 6.0
    else:
        comp = 0.0

    # 但「没人评论」有两种含义：机会好，或者根本没人信这事能成。
    # 后者可以测：开出成百上千个赏金、却一条维护者确认的成交都没有。
    # 实测 bad-antics/lateralus-lang：283 个开着、15 条关闭全是作者自己关、
    # 每条 0 评论 —— 它靠「0 评论」白吃 20 分竞争分，排进了前五。
    # 这不是竞争小，是没人打算碰。所以付款历史已知且极差时，竞争分不能给满。
    if payout is not None and payout.get("ok"):
        maint_ok = payout.get("maint_completed", 0)
        open_pile = payout.get("open", 0)
        if maint_ok == 0 and open_pile >= 20:
            comp = min(comp, 6.0)

    # 3) 新鲜度 0-12（3-14 天甜蜜区）
    if age < 1:
        fresh = 5.0
    elif age < 3:
        fresh = 10.0
    elif age <= 14:
        fresh = 12.0
    elif age <= 30:
        fresh = 8.0
    else:
        fresh = 3.0

    # 4) 仓库健康 0-12
    # 查不到仓库信息（额度耗尽 / 网络失败）时给中性分，不要给 0 ——
    # 「不知道」和「很差」是两件事，混在一起会让排在后面的好项目被误杀。
    if not repo:
        health = 4.5
    else:
        health = 0.0
        if days_old(repo.get("pushed_at")) <= 30:
            health += 6.5
        elif days_old(repo.get("pushed_at")) <= 90:
            health += 3.2
        stars = repo.get("stargazers_count", 0) or 0
        if 10 <= stars <= 500:
            health += 5.5
        elif stars < 10:
            health += 3.2
        elif stars <= 5000:
            health += 4.0
        else:
            health += 1.6

    # 但「还在推代码」不等于「赏金还有人付」。
    # 实测 hyperlane-xyz/hyperlane-monorepo：pushed_at 两天前（健康拿满 6.5 分），
    # 可最后一条维护者确认的赏金是 **249 天前**，49 条 open 里 2026 年零人回复。
    # 代码在写 = 有人在为产品干活；赏金有人确认成交 = 有人会为你这一单掏钱。
    # 后者才决定你做完拿不拿得到钱。
    #
    # 一开始我用「issue 队列最近有没有人关」当判据，实测无效：
    # hyperlane 队列 1.5 天前还在关 issue（天天在关），赏金却 249 天没动过。
    # 它关的是别的 issue —— 队列活跃 ≠ 赏金在发。
    if payout is not None and payout.get("ok", True):
        last_paid = payout.get("last_paid_days")
        if last_paid is None:
            # 截断时只能看到最近的 100 条，看不到不代表没有
            activity_note = "样本里没有成交" if payout.get("capped") else "从没付过"
        elif last_paid > DRY_DAYS:
            health *= 0.35
            activity_note = f"最后一次 {int(last_paid)} 天前"
        elif last_paid > DRY_DAYS / 2:
            health *= 0.7
            activity_note = f"最后一次 {int(last_paid)} 天前"
        else:
            activity_note = f"最后一次 {int(last_paid)} 天前"
    else:
        activity_note = "未查"

    # 5) 可做性 0-11
    feas = 0.0
    if re.search(r"`[^`\n]+\.(py|js|ts|go|rs|md|java|rb)`|(?:in|at)\s+`?[\w/.-]+\.\w{1,4}`?", body):
        feas += 3.7
    if 0 < len(body) < 1500:
        feas += 3.0
    if re.search(r"(steps to reproduce|reproduce|expected|actual|should)", body, re.I):
        feas += 2.2
    feas += LANG_BONUS.get((repo.get("language") or "").lower(), 0) * 0.7
    feas = min(feas, 11.0)

    # 6) 付款历史 0-20 —— 这一维最难伪造
    if payout is None:
        payout_score, payout_note = 9.0, "未查"
    else:
        payout_score, payout_note = pay_score(
            payout.get("open", 0),
            payout.get("maint_completed", 0),
            payout.get("maint_rejected", 0),
            payout.get("self_closed", 0),
        )

    total = pay + comp + fresh + health + feas + payout_score

    # 合并率：如果这个项目根本不合并别人提的 PR，赏金写得再漂亮也拿不到。
    # 这一维和「赏金」完全独立 —— 不管项目用不用 bounty 标签，都有 PR 记录。
    # 实测 Ayush441-python/AUREN：179 条 issue 全挂 [Bug Bounty]，281 个 PR，合并 1 个。
    # 它靠「0 评论 + 写了金额」白吃了竞争分与赏金分，排到了第一名。
    # 判定封顶：这才是真正的过滤器
    if verdict == "FARM":
        total = min(total, 12.0)
    elif verdict == "SUSPECT":
        total = min(total, 30.0)

    # 合并率极低时直接压分（不是降档，是压分）——
    # 因为这不是「优先级低一点」，是「这条路根本不通」。
    # 阈值 20%：实测真项目最低 57%（hanzoai/cloud），假项目最高 2.8%（lateralus）。
    if merge_dead:
        total = min(total, 15.0)

    # 「写没写金额」不进分数，只进排序档次。
    # 一开始试过直接封顶 45 分，结果前 12 名全并列 45.0 —— 区分度被削平了，
    # 等于用一个更糟的问题换掉原来的问题。它该影响的是「谁先被看到」，
    # 不是「这条本来值多少分」。
    # tier=0 写了真钱，tier=1 没写或写了不算钱的。排序时 tier 优先，同档内比分数。
    #
    # 这里必须和赏金那一维用同一个门槛：之前是 `amt > 0`，
    # 于是 $0.035 也算「写了金额」，和 $500 同处第一档 ——
    # 分数上已经把它打到 0 了，档次上却又把它放回前排。
    tier = 0 if amt >= MIN_BOUNTY_USD else 1

    # 「这个项目到底付过钱没有」也进档次，理由同上：它是前提，不是加分项。
    # 实测 bad-antics/lateralus-lang：283 个开着、15 条关闭全是作者自己关、
    # 零维护者确认 —— 满分 100 的维度里它只被扣了 17.5 分，
    # 于是三条 $10/$25 的小活仍然排进前五，把真付钱的项目挤下去了。
    # 一个从来没兑现过的项目，写明 $5000 也只是个愿望。
    zero_payout = (
        payout is not None
        and payout.get("ok", True)
        and payout.get("maint_completed", 0) == 0
        and payout.get("self_closed", 0) >= 3
    )
    if zero_payout:
        tier += 1

    # 「这个项目还在不在付钱」也是前提，不是加分项。
    # 一个四个月没有过任何一笔维护者确认成交的项目，赏金写得再高也只是历史。
    # 单独降一档：它和 zero_payout 是两件事
    # （从没付过 vs 付过但现在停了，后者至少说明流程是通的）。
    last_paid = (payout.get('last_paid_days')
                if (payout is not None and payout.get('ok', True)) else None)
    if (last_paid is None and payout is not None and payout.get('ok', True)
            and payout.get('maint_completed', 0) > 0):
        # 有成交记录却算不出最近一次（capped 时样本不全），不罚，只当不知道
        last_paid = None
    dry_project = last_paid is not None and last_paid > DRY_DAYS
    if dry_project:
        tier += 1

    # 合并率过低是「这条路不通」，比「优先级低」严重得多，单独落一个更低的档。
    # 实测排序效果：AUREN 从第 1 名掉到筛选线之外。
    if merge_dead:
        tier += 2

    # 已交付 / 名额已满：不是「排后面」，是「这条已经没了」。
    # 比合并率更彻底，所以单独再降两档。
    if taken:
        tier += 2

    # 「没查到」不能排在「查过且不错」前面。
    # 一次网络抖动就会让一批行拿中性 9 分，而它们的中性分和真好项目的高分
    # 在排序里是同权的 —— 于是抖动一下，假项目就浮上来了。
    # 实测：某轮扫描代理抖了一次，28 条「真实」里有 9 条写着「未查」。
    # 单独查一遍它们其实都很好（hanzoai/s3 甚至是 4/6 维护者确认）。
    # 所以降一档，但不动分数 —— 分数表达「这条值多少」，档次表达「多可信」。
    unmeasured = payout is None or (merge is not None and not merge.get("ok"))
    if unmeasured:
        tier += 1

    return {
        "score": round(max(0.0, min(100.0, total)), 1),
        "raw": round(pay + comp + fresh + health + feas + payout_score, 1),
        "tier": tier,
        "verdict": verdict,
        "hits": hits,
        "payable": PAYABLE_HINT[verdict],
        "payout": round(pay, 1),
        "competition": round(comp, 1),
        "freshness": round(fresh, 1),
        "health": round(health, 1),
        "feasibility": round(feas, 1),
        "history": round(payout_score, 1),
        "history_note": payout_note,
        "activity_note": activity_note,
        "merge_rate": (round(merge_rate, 4) if merge_rate is not None else None),
        "merge_note": merge_note,
        "merge_dead": merge_dead,
        "amount": amt,
        "age_days": round(age, 1),
        "comments": comments,
        "lang": repo.get("language") or "",
        "stars": repo.get("stargazers_count", 0) or 0,
        "archived": archived,
    }


# ---------------------------------------------------------------- 输出

TAG = {"REAL": "真", "SUSPECT": "疑", "FARM": "假"}

# 排序第一维：这条东西**能不能碰**。真实 > 存疑 > 农场。
#
# 一开始排序只看 tier（写没写金额），结果踩了两次同一个坑：
# 那些被判定成「疑」、已经封顶 30 分的假项目，只要标题里写个 `$175`，
# 就带着 25 分压在了 63.9 分的真任务前面 ——
# 表格看起来像是「分低的排前面」，实际是排序口径错了。
#
# 真假和「值不值得」是两个问题：先回答「碰不碰得」，再回答「值多少」。
# verdict 已经在分数里体现过（FARM 封 12、SUSPECT 封 30），
# 所以把它提到排序第一维不会重复惩罚，只是不再让封顶后的低分靠金额插队。
_VERDICT_RANK = {"REAL": 0, "SUSPECT": 1, "FARM": 2}


def sort_key(row):
    """排序：真假 → 前提档次 → 分数 → 天序。

    分数本身不动，只改顺序。这样表格里的分数仍然可读、可比，
    而真正能直接换成钱的那些会排在前面。
    """
    m = row["meta"]
    return (_VERDICT_RANK.get(m.get("verdict"), 1),
            m.get("tier", 1), -m["score"], m["age_days"])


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
            f" + 新鲜{m['freshness']:>4} + 健康{m['health']:>4} + 可做{m['feasibility']:>4}"
            f" + 兑现{m.get('history', 0):>4}"
            f"{'  (' + m.get('history_note', '') + ')' if m.get('history_note') else ''}"
            f"{'  [付款 ' + m.get('activity_note', '') + ']' if m.get('activity_note') and m.get('activity_note') != '未查' else ''}"
            f"{'  [合并 ' + m.get('merge_note', '') + ']' if m.get('merge_dead') else ''}"
            f"{cap}"
        )


def write_csv(rows, path):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["score", "tier", "verdict", "payable", "repo", "number", "title",
                    "amount_usd", "comments", "age_days", "language", "stars",
                    "history", "history_note", "activity_note",
                    "merge_rate", "merge_note", "hits", "url"])
        for r in rows:
            m = r["meta"]
            w.writerow([m["score"], m.get("tier", 1), m["verdict"], m["payable"],
                        r["repo"], r["number"],
                        r["title"], m["amount"], m["comments"], m["age_days"],
                        m["lang"], m["stars"],
                        m.get("history", ""), m.get("history_note", ""),
                        m.get("activity_note", ""),
                        m.get("merge_rate", ""), m.get("merge_note", ""),
                        "; ".join(m["hits"]), r["url"]])
    print(f"\n[csv] {path}")


def load_csv(path):
    """把 CSV 还原成 rows，用于不重跑扫描也能出报告。"""
    rows = []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        for d in csv.DictReader(f):
            try:
                hist = float(d.get("history") or 0)
            except ValueError:
                hist = 0.0
            rows.append({
                "title": d.get("title", ""),
                "repo": d.get("repo", ""),
                "number": d.get("number", ""),
                "url": d.get("url", ""),
                "meta": {
                    "score": float(d.get("score") or 0),
                    "tier": int(float(d.get("tier") or 0)) if d.get("tier") else (
                        0 if float(d.get("amount_usd") or 0) > 0 else 1),
                    "verdict": d.get("verdict") or "SUSPECT",
                    "payable": d.get("payable") or "",
                    "amount": float(d.get("amount_usd") or 0),
                    "comments": int(float(d.get("comments") or 0)),
                    "age_days": float(d.get("age_days") or 0),
                    "lang": d.get("language") or "",
                    "stars": int(float(d.get("stars") or 0)),
                    "history": hist,
                    "history_note": d.get("history_note") or "",
                    "activity_note": d.get("activity_note") or "",
                    "merge_rate": (float(d["merge_rate"]) if d.get("merge_rate") else None),
                    "merge_note": d.get("merge_note") or "未查",
                    "merge_dead": False,
                    "hits": [h for h in (d.get("hits") or "").split("; ") if h],
                },
            })
    rows.sort(key=sort_key)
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
        # 这笔钱值不值得为它花两小时 —— 只看这一件事
        if m["amount"] >= 100:
            why.append(f"标价 ${m['amount']:.0f}，值得花时间")
        elif m["amount"] > 0:
            why.append(f"标价 ${m['amount']:.0f}")
        if m.get("history", 9.0) >= 16.0:
            why.append(f"这个项目真付过钱（{m.get('history_note', '')}）")
        elif m.get("history", 9.0) <= 3.0:
            why.append("⚠️ 这个项目关过不少赏金 issue，但一条都没兑现")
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


# 标题里带这种占位符 = 有人拿脚本批量套模板发的。
# 例：「Answer the 2 linked question(s)」—— 真人不会把变量留在标题里。
# 这种不需要攒够 3 条才判：出现一次就说明是模板。
RE_PLACEHOLDER_TITLE = re.compile(r"\(s\)|\{[a-zA-Z_]+\}|\bN\(s\)\b", re.I)


def _is_template(title):
    return bool(RE_PLACEHOLDER_TITLE.search(title or ""))


def _sig(t):
    """标题指纹：去掉数字/金额/标点，剩下的骨架。同骨架 = 同一条。"""
    return re.sub(r"[\d\$\.,]+", "", (t or "").lower()).strip()[:90]


def _downgrade(m, cap=30.0, payable="需核实"):
    if m["verdict"] == "REAL":
        m["verdict"] = "SUSPECT"
    m["score"] = min(m["score"], cap)
    m["payable"] = payable


def post_process(rows):
    """全局判定：批量复制标题 + 代币当赏金 + 模板标题。"""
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

    # 标题里留着变量（(s) / {name}）—— 脚本套模板发的，不需要凑够三条
    for r in rows:
        if _is_template(r["title"]):
            tag = "标题是模板(带占位符)"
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
                # 金额清零了，档次也得跟着退。
                # 只清金额不降档，就会留下「金额 0 却还在第一档」的行 ——
                # 而第一档是「有真钱」的意思，排在它前面的都是要真掏钱看的。
                # 实测 EquinoxCore-Foundation/equinox-core#3：补查过付款历史，
                # tier 停在 score_one 算出的 0，amount 却被这里改成 0，
                # 于是它顶着「金额 0、第一档」混在一堆有报价的条目里。
                m["tier"] = max(int(m.get("tier") or 0), 1)
                _downgrade(m, cap=20.0, payable="代币/需核实")
    return rows


# ---------------------------------------------------------------- 付款历史补查
#
# 为什么要单独一步、而不是在 score_one 里顺手查：
# 先按「不含付款历史」的分排一遍 → 只对最前面的候选查 →
# 拿真数据重算 → 再排一遍。没查到的那些保留「未查」，不给假分数。
#
# 走 GraphQL：一次请求同时拿到 open 数和「谁关的」，且不吃 search 额度
# （search 只有 30/分钟，查十几个仓库就见底；graphql 是 5000/小时）。

MAX_ENRICH_ISSUES = 40   # 只补查最靠前的这么多条
MAX_ENRICH_REPOS = 18    # 最多查这么多个仓库


def enrich_payout(rows, issue_by_key, limit_issues=MAX_ENRICH_ISSUES,
                  limit_repos=MAX_ENRICH_REPOS, quiet=False):
    """给排在前面的候选补上「付款历史」这一维，原地更新 meta。"""
    if not issue_by_key:
        return rows
    if not _TOKEN:
        if not quiet:
            print("  [付款历史] 没有 GITHUB_TOKEN，跳过这一维（GraphQL 需要 token）",
                  file=sys.stderr)
        return rows

    pending = [r for r in rows if r["meta"]["verdict"] != "FARM"][:limit_issues]

    # 按出现顺序收集仓库（去重、限量）
    order, seen = [], set()
    for r in pending:
        if r["repo"] in seen:
            continue
        if len(order) >= limit_repos:
            break
        label = bounty_label_of(
            [l.get("name", "") for l in (issue_by_key.get((r["repo"], r["number"])) or {}).get("labels", [])],
            (issue_by_key.get((r["repo"], r["number"])) or {}).get("title", ""),
        )
        if label:
            seen.add(r["repo"])
            order.append((r["repo"], label))

    if not order:
        return rows

    if not quiet:
        print(f"  补查付款历史：{len(order)} 个仓库 × 1 次 GraphQL", file=sys.stderr)

    lookup = {}
    merges = {}
    for repo_name, label in order:
        hist = pay_history(repo_name, label)
        if hist.get("ok"):
            lookup[repo_name] = hist
        else:
            if not quiet:
                print(f"     {repo_name:<40} 查询失败，保留「未查」", file=sys.stderr)
            continue
        # 合并率：不管有没有 bounty 标签都查得出来，比付款历史更普适
        mh = merge_health(repo_name)
        if mh.get("ok"):
            merges[repo_name] = mh
        if not quiet:
            rate = mh.get("rate")
            rtxt = f"{rate*100:.1f}%" if rate is not None else "没有 PR"
            print(f"     {repo_name:<40} 维护者确认 {hist['maint_completed']:>3}"
                  f" / 自关 {hist['self_closed']:>3}"
                  f" / 合并 {rtxt:>7}"
                  f"{'  (样本已截断)' if hist['capped'] else ''}", file=sys.stderr)
        time.sleep(0.4)  # graphql 5000/小时，不用省

    if not lookup and not merges:
        return rows

    # 用真数据重算这些仓库的分数
    for r in rows:
        hist = lookup.get(r["repo"])
        mh = merges.get(r["repo"])
        if hist is None and mh is None:
            continue
        it = issue_by_key.get((r["repo"], r["number"]))
        if not it:
            continue
        repo = _repo_cache.get(r["repo"], {})
        r["meta"] = score_one(it, repo, 0, payout=hist, merge=mh)
    return rows


# ---------------------------------------------------------------- 仓库视角

# 按「单条任务」排名有个结构性缺陷：垃圾仓库会一直占前排。
#
# 实测：一次扫描的前 12 名里，`IES-BoilerRoom` 占 4 条、`Ayush441-python/AUREN`
# 占 1 条、`madin-ll/bounty-pipeline-e2e-verify` 占 1 条 —— 六条来自三个不该碰的仓库，
# 而它们排这么前是因为「新 + 零评论」在单条打分里等于高分。
#
# 但真正要回答的问题不是「今天挑哪条」，是「这半年往哪个项目里投」。
# 那个问题的答案不在一批 issue 里，在一个仓库上：它还在付钱吗、付得多不多、
# 抢的人多不多。所以单独做一个仓库排名。
_RE_MAINT = re.compile(r"(\d+)\s*/\s*(\d+)\s*维护者确认")
_RE_SELF = re.compile(r"(\d+)\s*条(?:全)?自关")
_RE_LAST = re.compile(r"最后一次\s*(\d+)\s*天前")


def pay_from_note(history_note, activity_note):
    """离线下从 CSV 的两列文本复原一份 pay_history 形状的数据。

    在线时 pay_history() 要发 GraphQL；离线看 CSV 时不能发请求，
    但 write_csv 已经把结论写成了人话（'94/100 维护者确认'、'1 条自关'、
    '最后一次 5 天前'），足够反推。认不出的返回 None（等于「未查」），
    宁可让这个仓库排到最后，也不要凭猜测给它分数。
    """
    hn = (history_note or "").strip()
    an = (activity_note or "").strip()
    if not hn or hn == "未查":
        return None

    maint = 0
    self_closed = 0
    capped = False
    m = _RE_MAINT.search(hn)
    if m:
        maint = int(m.group(1))
        capped = int(m.group(2)) >= 100   # 分母到 100 = 当时采样被截断
    else:
        m = _RE_SELF.search(hn)
        if m:
            self_closed = int(m.group(1))
        # '无成交记录' / '无历史' 落到这里，maint 保持 0

    last_paid = None
    m = _RE_LAST.search(an)
    if m:
        last_paid = float(m.group(1))
    # '从没付过' / '未查' 都留 None

    return {
        "open": 0,                 # 离线拿不到真实在办数，由调用方用样本数代替
        "maint_completed": maint,
        "maint_rejected": 0,
        "self_closed": self_closed,
        "ok": True,
        "capped": capped,
        "last_paid_days": last_paid,
    }


def repo_board(rows, issue_by_key, limit=25, quiet=False, offline=False):
    """按仓库聚合，回答「往哪里投」。返回排好序的列表。"""
    from collections import defaultdict

    agg = defaultdict(lambda: {"issues": 0, "comments": 0, "amounts": [],
                               "titles": [], "verdicts": set()})
    for r in rows:
        m = r["meta"]
        a = agg[r["repo"]]
        a["issues"] += 1
        a["comments"] += m.get("comments", 0)
        if m.get("amount", 0) > 0:
            a["amounts"].append(m["amount"])
        a["titles"].append(r["title"])
        a["verdicts"].add(m["verdict"])

    out = []
    for repo_name, a in agg.items():
        it = next((issue_by_key.get((repo_name, r["number"]))
                   for r in rows if r["repo"] == repo_name), None)
        if offline:
            # 离线：不能发请求，从 CSV 里已有的那两列文字复原。
            first = next((r for r in rows if r["repo"] == repo_name), None)
            fm = (first or {}).get("meta", {})
            hist = pay_from_note(fm.get("history_note"), fm.get("activity_note"))
            # 在办条数拿不到真的，用这次样本数当**下界**（这些确实开着）。
            opened = a["issues"]
        else:
            labels = [l.get("name", "") for l in (it or {}).get("labels", [])]
            title = (it or {}).get("title", "")
            label = bounty_label_of(labels, title)
            hist = pay_history(repo_name, label) if label else None
            opened = (hist or {}).get("open", 0)

        maint = (hist or {}).get("maint_completed", 0)
        last_paid = (hist or {}).get("last_paid_days")
        capped = (hist or {}).get("capped", False)

        # 竞争：这里每条 issue 平均多少评论。仓库级比单条稳 ——
        # 单条 0 评论可能只是还没人看见，整个仓库都 0 才是没人抢。
        avg_comments = a["comments"] / a["issues"] if a["issues"] else 0

        # 分三块：还活着吗 / 付得多吗 / 挤吗
        if hist is None:
            alive = 9.0
            alive_note = "未查"
        elif maint == 0:
            alive = 0.0 if not capped else 2.0
            alive_note = "从没付过" if not capped else "样本无成交"
        elif last_paid is not None and last_paid > DRY_DAYS:
            alive = 3.0
            alive_note = f"最后 {int(last_paid)} 天前"
        elif last_paid is not None:
            alive = 20.0
            alive_note = f"最后 {int(last_paid)} 天前"
        else:
            alive = 12.0
            alive_note = "停付日期不明"

        # 付得多不多：用「确认成交数」当代理。
        # 不知道单价（每个仓库标法不同），但确认成交多的项目，
        # 平均来看流程更顺、维护者更常人在。
        if maint >= 40:
            volume = 20.0
        elif maint >= 15:
            volume = 15.0
        elif maint >= 5:
            volume = 10.0
        elif maint >= 1:
            volume = 5.0
        else:
            volume = 0.0

        # 挤不挤：每条 open issue 的平均评论。0 最好，>5 基本别想。
        if avg_comments <= 0.5:
            crowd = 15.0
        elif avg_comments <= 2:
            crowd = 11.0
        elif avg_comments <= 5:
            crowd = 6.0
        else:
            crowd = 0.0

        # 但「没人评论」有两种：没人抢，和没人有兴趣。
        # 一个从没付过钱的仓库，0 评论不是清静，是坟场 —— 给它 15 分等于
        # 推荐一个空房子。实测过：relayhop/sn-monetization-runtime 从没付过、
        # 0 评论、5 条开着，靠这一项拿了 22 分，排在真付过钱的仓库上面。
        # 只有当「确认成交数为 0 且样本没被截断」时才扣；截断了说明我们没看全，不罚。
        if maint == 0 and not capped:
            crowd = 0.0

        # 当前有多少活可干。
        # 这里踩过一个坑：一开始直接按「开着多少条」给分，于是
        # freedom-winds/BountyScout（1185 条 open、0 条兑现）拿了满分 10。
        # 1185 条开着不是「活多」，是**没人关**——那是积压，不是工作量。
        # 判据要加一条：打开的和关掉的得是个正常比例。
        closed_any = maint + (hist or {}).get("self_closed", 0) if hist else 0
        if opened >= 20 and maint == 0:
            stock = 0.0          # 一堆开着的、没人兑现过 = 垃圾堆
        elif opened >= 10:
            stock = 10.0
        elif opened >= 3:
            stock = 7.0
        elif opened >= 1:
            stock = 4.0
        else:
            stock = 0.0
        # 开着的远多于关掉的（比如 20 开 1 关），也说明没人管
        if stock > 0 and opened >= 10 and closed_any < opened * 0.2:
            stock *= 0.3

        score = alive + volume + crowd + stock

        # 判定会传染：一个仓库里抽到的样本大半是 SUSPECT/FARM，
        # 说明这个仓库本身有问题，不是某一条任务的问题。
        vs = a["verdicts"]
        if "FARM" in vs:
            score = min(score, 8.0)
        elif sum(1 for v in vs if v == "SUSPECT") >= 2:
            score = min(score, 18.0)

        out.append({
            "repo": repo_name,
            "score": round(score, 1),
            "alive": round(alive, 1),
            "alive_note": alive_note,
            "volume": round(volume, 1),
            "crowd": round(crowd, 1),
            "stock": round(stock, 1),
            "maint": maint,
            "opened": opened,
            "last_paid": last_paid,
            "issues": a["issues"],
            "avg_comments": round(avg_comments, 1),
            "verdicts": a["verdicts"],
            "capped": capped,
            "offline": offline,
            "sample_title": a["titles"][0] if a["titles"] else "",
        })

    # 「未查」不能靠 9 分中性分混进前排。
    # 中性分是给单条任务用的（不知道就别罚那一条），
    # 但仓库榜是用来做长期决定的，没数据就不该被推荐 —— 排到最后。
    out.sort(key=lambda x: (x["alive_note"] == "未查", -x["score"]))
    return out[:limit]


def render_board(board):
    if not board:
        print("没有可排的仓库。")
        return
    if board[0].get("offline"):
        print("\n[离线] 分数从 CSV 的两列文字复原；「开」是本次样本里这一仓库的任务条数，"
              "真实在办数只会更多。")
    print(f"\n{'仓库':<44} {'分':<6} {'成交':<5} {'开':<4} {'均评':<5} {'最后成交':<12}")
    print("-" * 96)
    for b in board:
        print(f"{b['repo'][:43]:<44} {b['score']:<6} {b['maint']:<5} {b['opened']:<4} "
              f"{b['avg_comments']:<5} {b['alive_note']:<12}")
    print("\n分 = 还活着(20) + 付得多(20) + 不挤(15) + 有活(10)。满分 65。")
    print("这一栏回答的是「往哪个项目长期投」，不是「今天做哪条」。")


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
    ap.add_argument("--no-history", action="store_true",
                    help="跳过付款历史补查（省请求，但会丢掉最硬的那一维）")
    ap.add_argument("--board", action="store_true",
                    help="按仓库排名（往哪个项目投），而不是按单条任务")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    # 离线模式：完全不发请求
    if args.from_csv:
        rows = load_csv(args.from_csv)
        rows = post_process(rows)
        rows.sort(key=sort_key)
        if args.real_only:
            rows = [r for r in rows if r["meta"]["verdict"] != "FARM"]
        if args.recheck:
            write_csv(rows, args.from_csv)
        render(rows, args.top)
        if args.board:
            # 离线：issue_by_key 传空，仓库维数据从 CSV 那两列文字复原
            render_board(repo_board(rows, {}, offline=True))
        if args.report:
            write_report(rows, args.report)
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

    # 第一轮排序：此时「付款历史」还是中性分，只用来决定先查谁
    rows.sort(key=sort_key)

    # 补查最靠前那批仓库的付款历史，然后重算分数
    if not args.no_history:
        issue_by_key = {(repo_of(i), i.get("number")): i for i in issues}
        rows = enrich_payout(rows, issue_by_key, quiet=args.quiet)
    elif not args.quiet:
        print("  [跳过] --no-history：不查付款历史", file=sys.stderr)

    rows = post_process(rows)
    rows.sort(key=sort_key)
    if args.real_only:
        rows = [r for r in rows if r["meta"]["verdict"] != "FARM"]

    render(rows, args.top)

    if args.board:
        bb = repo_board(rows, issue_by_key if not args.no_history else
                        {(repo_of(i), i.get("number")): i for i in issues})
        render_board(bb)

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


def cli():
    """Console-script entry point: `bounty-scout --top 3`."""
    sys.exit(main())


if __name__ == "__main__":
    sys.exit(main())
