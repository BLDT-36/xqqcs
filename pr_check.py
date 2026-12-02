#!/usr/bin/env python3
"""Check whether a GitHub issue is actually worth writing a PR for.

`bounty_scout` answers "which bounty is worth doing".  This answers the
question that comes right before: **is this issue still mine to take, and will
this repo merge it at all?**

Three things kill a PR that looked free.  All three happened on 2026-11-30:

  1. someone already opened the PR - and the issue page does not say so.
     CycloneDX #1075 said "ready to be worked on", had no assignee and one
     comment; PR #1080 had been open for five days.  The issue timeline never
     mentioned it.
  2. the repo has never merged anything from an outsider.
     stratum-open: 124 PRs from members, 122 merged.  30 from everyone else,
     1 merged - ever.
  3. the maintainers close bursts of PRs as noise.
     Same repo, 24 PRs in one day from one person, all closed: "mass opening
     PRs isn't healthy".

A fourth thing only looks like a signal:

  `author_association: NONE` does not mean stranger.  On plotly/dash every
  recently merged PR says NONE, including core developers.  The value that
  actually means "never contributed here before" is FIRST_TIME_CONTRIBUTOR.

Usage:
    python pr_check.py OWNER/REPO 123
    python pr_check.py --json OWNER/REPO 123
"""

import datetime as dt
import json
import re
import sys

import bounty_scout as bs


# ---------------------------------------------------------------- helpers

def parse_iso(text):
    """GitHub timestamps -> aware datetime, or None."""
    if not text:
        return None
    try:
        return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def days_since(when, now=None):
    if when is None:
        return None
    now = now or dt.datetime.now(dt.timezone.utc)
    return (now - when).total_seconds() / 86400.0


# Words that carry no topic.  Without this list every PR in the repo "matches"
# every issue: "fix", "test", "add" appear in half of all titles.
STOP = frozenset("""
    test tests testing fix fixes fixed fixing update updates updated add adds
    adding remove removes removed make makes making use uses using used only
    more than then there their which while after before about also been being
    some such them they this that from into with when what have has does doesn
    should would could will cannot issue issues pull request requests code file
    files line lines docs documentation readme support supports allow allows
    handle handles handling case cases rule rules error errors value values
    name names type types change changes changed check checks new like same
""".split())


def keywords(title):
    """Topic words of a title, long enough to be meaningful."""
    return [w for w in re.findall(r"[a-z0-9_]{4,}", (title or "").lower())
            if w not in STOP]


def collision(prs, number, title):
    """Find an open PR that may already cover this issue.

    Returns (pr, why, strength) or (None, "", "").  Three tests, cheapest first:
      - the PR text names the issue (`#123`, `issues/123`)   -> strength "ref"
      - the PR *title* shares three or more topic words       -> strength "strong"
      - the PR *title* shares two topic words                 -> strength "weak"

    Two words is a lead, not a verdict.  Only the title is compared, never the
    body: a body names half the vocabulary of the module it touches, and
    paraspell #2733 was flagged against #2740 purely because that body said
    "swap" and the issue title did too - #2740 actually closes #2739.  Explicit
    references still come from the body, because that is where `Closes #123`
    lives.

    The weak tier exists because a two-word hit is usually a shared module
    name: #2180 "fix(swap): include destination origin fee when swap originates
    on exchange" shares "swap" and "exchange" with a docs issue about removed
    dex names.  Same module, different work.  Saying "go look at #2180" is
    honest; saying "someone already did this" is not.
    """
    words = keywords(title)
    ref = re.compile(r"(?<![\w#])#%d(?!\d)" % number)
    for pr in prs:
        text = (pr.get("title") or "") + "\n" + (pr.get("body") or "")
        if ref.search(text) or "/issues/%d" % number in text:
            return pr, "直接引用了 #%d" % number, "ref"
        low = (pr.get("title") or "").lower()
        hits = [w for w in words if w in low]
        if len(hits) >= 3:
            return pr, "标题重合：" + "、".join(hits[:3]), "strong"
        if len(hits) == 2:
            return pr, "标题共用词：" + "、".join(hits), "weak"
    return None, "", ""


NEWCOMERS = ("FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER")


def assoc_counts(prs):
    out = {}
    for pr in prs:
        a = pr.get("author_association") or "NONE"
        out[a] = out.get(a, 0) + 1
    return out


def last_newcomer_days(merged, now=None):
    """Days since the newest merged PR from someone new to this repo.

    None means: in the sample we looked at, no newcomer ever got merged.
    """
    best = None
    for pr in merged:
        if (pr.get("author_association") or "") not in NEWCOMERS:
            continue
        d = days_since(parse_iso(pr.get("merged_at")), now)
        if d is None:
            continue
        if best is None or d < best:
            best = d
    return best


def outsiders_merged(merged, me=""):
    """How many people other than me got merged while not being members.

    `FIRST_TIME_CONTRIBUTOR` only exists on a person's first PR; after that the
    same human shows up as `CONTRIBUTOR`.  So counting newcomers alone says
    "nobody new ever got in" for a repo that in fact takes outside work all the
    time.  This is the number that actually answers "is the door open".
    """
    seen = set()
    for pr in merged:
        assoc = pr.get("author_association") or ""
        login = (pr.get("user") or {}).get("login") or ""
        if assoc in ("CONTRIBUTOR", "NONE") and login and login != me:
            seen.add(login)
    return len(seen)


def closed_batches(closed_unmerged, min_size=5, window_hours=24):
    """Bursts of PRs from one author that were all closed without merging.

    A single author with `min_size` closures inside one window is the shape of
    "mass opening PRs".  Returns [(login, count, first_at), ...].
    """
    by_author = {}
    for pr in closed_unmerged:
        login = (pr.get("user") or {}).get("login")
        t = parse_iso(pr.get("created_at"))
        if login and t:
            by_author.setdefault(login, []).append(t)
    window = dt.timedelta(hours=window_hours)
    out = []
    for login, times in by_author.items():
        times.sort()
        for i, t0 in enumerate(times):
            burst = [t for t in times[i:] if t - t0 <= window]
            if len(burst) >= min_size:
                out.append((login, len(burst), t0))
                break
    out.sort(key=lambda x: -x[1])
    return out


_STEM_WORDS = 4


def title_stem(title, words=_STEM_WORDS):
    """The first few words of a title, as a batch fingerprint.

    `bounty_scout._sig` strips digits and punctuation, which is right for
    "billboard placement list, $150" but wrong here: a farm that enumerates
    targets ("Document privacy notes for alpha", "... for beta") keeps every
    word, so nothing ever groups.  A prefix groups the enumeration while still
    separating genuinely different asks.
    """
    cleaned = re.sub(r"[^a-z0-9 ]+", " ", (title or "").lower())
    return " ".join(cleaned.split()[:words])


def templated_titles(issues, min_seen=3):
    """Issue numbers whose title is one of `min_seen` or more of the same shape.

    A repo with thirty issues called "Document X" is not offering thirty tasks,
    it is running a generator.  Returns {number: how many share its shape}.
    """
    groups = {}
    for issue in issues:
        stem = title_stem(issue.get("title"))
        if stem:
            groups.setdefault(stem, []).append(issue["number"])
    out = {}
    for numbers in groups.values():
        if len(numbers) >= min_seen:
            for number in numbers:
                out[number] = len(numbers)
    return out


# First person plus an intent to do the work. Deliberately narrow: "I hit this
# too" is not a claim, and scoring it as one would cry wolf on every busy
# issue. Quoted lines are skipped, because answering a claim is not making one.
_RE_CLAIM = re.compile(
    r"\b(?:"
    r"i(?:'ll| will| can| could| want to| would like to|'d like to"
    r"| am going to|'m going to| am working on|'m working on)"
    r"\s+(?:take|work on|handle|fix|do|give (?:this|it) a (?:go|shot)|pick (?:this|it) up)"
    r"|can i (?:take|work on|handle|try)\b"
    r"|assign(?:ing)? (?:this|it) to me\b"
    r"|picking (?:this|it) up\b"
    r"|(?:i'm|i am) on (?:this|it)\b"
    r"|let me (?:take|handle) (?:this|it)\b"
    r")",
    re.IGNORECASE,
)


def claims(comments):
    """Comments that say someone is taking this issue on.

    -> [(login, created_at, excerpt)].  A claim leaves no trace on the issue
    itself: the assignee list stays empty and the timeline shows nothing, so
    the only way to see one is to open the thread. That is how four of them
    were missed before this check existed.
    """
    out = []
    for comment in comments or []:
        body = comment.get("body") or ""
        for line in body.splitlines():
            if line.lstrip().startswith(">"):
                continue
            if _RE_CLAIM.search(line):
                out.append((
                    (comment.get("user") or {}).get("login") or "?",
                    parse_iso(comment.get("created_at")),
                    line.strip()[:90],
                ))
                break
    return out


def verdict(issue, collision_pr, why, newcomer_days, merged_sample, batches,
            me="", strength="ref", outsiders=0, claim=None):
    """-> (level, [reasons]).  level is 别投 / 已提交 / 三思 / 可投."""
    reasons = []

    if collision_pr:
        author = (collision_pr.get("user") or {}).get("login", "?")
        number = collision_pr.get("number")
        if me and author == me:
            reasons.append("这个 issue 你自己已经开了 PR #%s（%s）—— 去跟进而非重写"
                           % (number, why))
            return "已提交", reasons
        if strength == "weak":
            # two shared words is usually a shared module name, not the same job
            reasons.append(
                "PR #%s（作者 %s）%s —— 只是线索，先点开确认是不是同一件事"
                % (number, author, why))
            level = "三思"
        else:
            reasons.append("已有 PR #%s 在做这件事（%s），作者 %s"
                           % (number, why, author))
            return "别投", reasons
    else:
        level = "可投"

    if issue.get("state") != "open":
        reasons.append("这个 issue 已经关了")
        level = "别投"
        return level, reasons

    if issue.get("assignees"):
        who = "、".join(a.get("login", "?") for a in issue["assignees"][:3])
        reasons.append("已经被指派给 %s" % who)
        level = "三思"

    if claim:
        who, when, excerpt = claim
        age = "%.0f 天前" % days_since(when) if when else "时间不详"
        if me and who == me:
            reasons.append("你自己在评论里认领过（%s）—— 先确认是不是已经开了 PR" % age)
            return "已提交", reasons
        # Not a verdict on its own: the claimer may have gone away, which is
        # exactly what #440 and #1068 looked like.
        reasons.append("评论里 @%s 已经认领（%s）：%s" % (who, age, excerpt))
        level = "三思"

    if merged_sample >= 50:
        if newcomer_days is None and not outsiders:
            reasons.append(
                "最近 %d 条已合 PR 里，既没有新人，也没有任何外部贡献者"
                " —— 这批合并记录里没见过外人" % merged_sample)
            level = "三思"
        elif newcomer_days is not None and newcomer_days > 120:
            reasons.append("最近一条新人 PR 被合并是 %.0f 天前" % newcomer_days)
            level = "三思"

    for login, count, first_at in batches[:1]:
        reasons.append(
            "%s 曾在 %s 前后一天内开 %d 个 PR，全被关掉 —— 维护者不吃批量提交"
            % (login, first_at.strftime("%Y-%m-%d"), count))
        if level == "可投":
            level = "三思"

    if level == "可投":
        reasons.append("没查到撞车，也没查到「不合外人」或「批量即拒」的痕迹")
    return level, reasons


# ---------------------------------------------------------------- fetching

def whoami():
    """The logged-in login, so a PR of our own is not reported as a stranger's."""
    try:
        return (bs.api_get("/user") or {}).get("login") or ""
    except Exception:
        return ""


def paged(path, params, cap=300):
    """Collect up to `cap` items, 100 per request.

    Search answers with `{"total_count": n, "items": [...]}` while the list
    endpoints answer with a bare array. Both shapes are accepted, because a
    search query that met only the list shape came back as silence: the caller
    read an empty result, not an error, and reported "nothing found".
    """
    out, page = [], 1
    while len(out) < cap:
        batch = bs.api_get(path, dict(params, per_page=100, page=page))
        if isinstance(batch, dict):
            batch = batch.get("items") or []
        if not isinstance(batch, list) or not batch:
            break
        out.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return out[:cap]


def opt_value(argv, name):
    """`--label x` and `--label=x` both work."""
    for i, a in enumerate(argv):
        if a == name and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return None


def soften_templated(level, reasons, repeats):
    """Move a clean candidate to "think twice" when its title is a template.

    A shared title shape is not proof of a farm, so this asks rather than
    refuses: the candidate stays visible, with the count in front of it.
    """
    if repeats and level == "可投":
        return "三思", ["同仓库另有 %d 条同模板标题，先确认这不是批量铺的任务"
                        % (repeats - 1)] + list(reasons)
    return level, reasons


# How many open PRs of your own is too many in one repo. Two is a
# coincidence, three is a queue: stratum's maintainer closed someone's 24 PRs
# in one day with "mass opening PRs isn't healthy", and open-devops-agent
# opened #254 to cap non-maintainers at three for the same reason. That cap is
# where this starts asking - not a day earlier, or it would nag on the second
# honest PR.
OWN_PR_LIMIT = 3


def own_prs(open_prs, me):
    """How many of those open PRs are yours."""
    if not me:
        return 0
    return sum(1 for pr in open_prs or [] if (pr.get("user") or {}).get("login") == me)


def warn_own_queue(level, reasons, mine, open_prs):
    """Flag a repo where you are already the queue.

    Not a verdict on whether the code is good - it is a fact about how the
    work will be read. Seven open PRs across three repos looks like a sweep
    even when every one of them is a separate afternoon.
    """
    if mine < OWN_PR_LIMIT:
        return level, reasons
    reasons = reasons + [
        "你自己在这个仓库还开着 %d 条 PR（open 共 %d 条）—— 再开一条就成批量了"
        % (mine, len(open_prs or []))
    ]
    if level == "可投":
        level = "三思"
    return level, reasons


def repo_survey(repo, label=None, limit=40):
    """Judge every candidate issue in one repo, in one pass.

    The PR lists are fetched once and every issue is judged against them
    locally, so twenty issues cost no more requests than one.
    """
    open_prs = paged("/repos/%s/pulls" % repo,
                     {"state": "open", "sort": "created", "direction": "desc"})
    closed_prs = paged("/repos/%s/pulls" % repo,
                       {"state": "closed", "sort": "updated", "direction": "desc"})
    merged = [p for p in closed_prs if p.get("merged_at")]
    rejected = [p for p in closed_prs if not p.get("merged_at")]
    newcomer = last_newcomer_days(merged)
    batches = closed_batches(rejected)
    me = whoami()
    outsiders = outsiders_merged(merged, me)

    params = {"state": "open", "sort": "created", "direction": "desc"}
    if label:
        params["labels"] = label
    # the issues endpoint returns pull requests too; they are not candidates
    issues = [i for i in paged("/repos/%s/issues" % repo, params, cap=limit * 3)
              if "pull_request" not in i][:limit]

    templated = templated_titles(issues)
    mine = own_prs(open_prs, me)

    rows = []
    for issue in issues:
        hit, why, strength = collision(open_prs, issue["number"],
                                       issue.get("title") or "")
        level, reasons = verdict(issue, hit, why, newcomer, len(merged), batches,
                                 me=me, strength=strength, outsiders=outsiders)
        repeats = templated.get(issue["number"], 0)
        level, reasons = soften_templated(level, reasons, repeats)
        level, reasons = warn_own_queue(level, reasons, mine, open_prs)
        # The thread is not fetched here: that would cost one request per
        # issue, and this mode's whole point is a fixed price. Say what was
        # not read rather than implying it was.
        if level == "可投" and (issue.get("comments") or 0) > 0:
            reasons = reasons + [
                "有 %d 条评论没读 —— "
                "认领通常只写在评论里，"
                "动手前扫一眼" % issue["comments"]
            ]
        rows.append({
            "number": issue["number"],
            "title": issue.get("title"),
            "level": level,
            "reasons": reasons,
            "templated": repeats,
            "own_prs": mine,
            "age_days": round(days_since(parse_iso(issue.get("created_at"))) or 0, 1),
        })

    free = [r for r in rows if r["level"] == "可投"]

    # Two separate questions.  "Does this repo take outside work at all" is a
    # property of the repo; "is anything here free to pick up" is a property of
    # this batch of issues.  Answering them with one word makes a welcoming
    # repo look closed the moment its good-first-issues happen to be taken.
    if len(merged) >= 50 and not outsiders:
        door = "关着"
        why_door = "抽样里 %d 条已合 PR 没有一个外人" % len(merged)
    elif len(merged) >= 50 and outsiders <= 2:
        door = "很窄"
        why_door = "%d 条已合 PR 里只有 %d 个外人" % (len(merged), outsiders)
    elif len(merged) >= 50:
        door = "开着"
        why_door = "%d 条已合 PR 里有 %d 个外人" % (len(merged), outsiders)
    else:
        door = "不知道"
        why_door = "已合 PR 样本只有 %d 条，不够判断" % len(merged)

    if not rows:
        call = "没有候选"
        why_call = "没取到这个标签下的 issue"
    elif free:
        call = "可以动手"
        why_call = "%d 条候选里有 %d 条没查出事" % (len(rows), len(free))
    elif door == "关着":
        call = "别碰"
        why_call = "没有干净候选，而且这个仓库不收外人"
    else:
        call = "这轮没活"
        why_call = "%d 条候选都被占了或撞车" % len(rows)

    return {
        "repo": repo,
        "label": label,
        "call": call,
        "why_call": why_call,
        "door": door,
        "why_door": why_door,
        "open_prs": len(open_prs),
        "closed_sampled": len(closed_prs),
        "merged_sampled": len(merged),
        "assoc_merged": assoc_counts(merged),
        "newcomer_days": newcomer,
        "outsiders_merged": outsiders,
        "batches": [[l, c, t.isoformat()] for l, c, t in batches[:3]],
        "own_prs": mine,
        "candidates": len(rows),
        "templated": len(templated),
        "issues": rows,
        "free": free,
    }


def render_survey(d):
    print()
    print("%s 体检%s" % (d["repo"], ("  [label: %s]" % d["label"]) if d["label"] else ""))
    print("=" * 78)
    print("仓库：%s —— %s" % (d["door"], d["why_door"]))
    print("候选：%s —— %s" % (d["call"], d["why_call"]))
    print()
    print("合并记录：开着 PR %d 条 / 抽样关掉 %d 条（合了 %d 条）"
          % (d["open_prs"], d["closed_sampled"], d["merged_sampled"]))
    if d["assoc_merged"]:
        print("  已合 PR 的作者身份：%s" % ", ".join(
            "%s=%d" % kv for kv in sorted(d["assoc_merged"].items(),
                                          key=lambda kv: -kv[1])))
    if d["newcomer_days"] is None:
        print("  最近一条新人 PR 被合并：抽样里没有")
    else:
        print("  最近一条新人 PR 被合并：%.0f 天前" % d["newcomer_days"])
    print("  外部贡献者（不含你）被合并过的：%d 人" % d["outsiders_merged"])
    if d["batches"]:
        print("  批量被整批关掉的人：%d 个" % len(d["batches"]))
    if d.get("own_prs"):
        print("  你自己在这个仓库开着 %d 条 PR" % d["own_prs"])
    if d["templated"]:
        print("  ⚠ 有 %d 条标题是同一个模板套出来的 —— 那不是 %d 个任务，是一个生成器"
              % (d["templated"], d["templated"]))
    if d["closed_sampled"] >= 300:
        print("  ⚠ 抽样到 300 条就停了，真实 PR 数更多 —— 上面这些数都是下界")
    print()
    if d["free"]:
        print("可以动手的（%d 条）：" % len(d["free"]))
        for r in d["free"]:
            print("  #%-6d %-52s 挂了 %.0f 天"
                  % (r["number"], (r["title"] or "")[:52], r["age_days"]))
            # the free line is the one place a caveat has to appear, or the
            # note this mode adds about unread threads never gets seen
            for extra in r["reasons"][1:]:
                print("        %s" % extra[:70])
    else:
        print("没有一条能动手。")
        if d["issues"]:
            print()
            print("被拦下的（前 8 条）：")
            for r in d["issues"][:8]:
                head = r["reasons"][0] if r["reasons"] else ""
                print("  #%-6d [%s] %s" % (r["number"], r["level"], head[:58]))
    print()


def main(argv):
    as_json = "--json" in argv
    label = opt_value(argv, "--label")
    limit_v = opt_value(argv, "--limit")
    as_title = opt_value(argv, "--as-title")
    skip = {v for v in (label, limit_v, as_title) if v}
    args = [a for a in argv
            if not a.startswith("-") and a not in skip]

    # one argument with a slash = survey the whole repo
    if len(args) == 1 and "/" in args[0]:
        d = repo_survey(args[0], label, int(limit_v or 40))
        if as_json:
            print(json.dumps(d, ensure_ascii=False, indent=2))
        else:
            render_survey(d)
        return 0 if d["call"] == "可投" else 1

    if len(args) != 2 or "/" not in args[0]:
        print("usage: pr-check OWNER/REPO ISSUE_NUMBER"
              " [--as-title 'the title you are about to use'] [--json]",
              file=sys.stderr)
        print("       pr-check OWNER/REPO [--label 'good first issue']"
              " [--limit 40] [--json]", file=sys.stderr)
        print("       (from a checkout: python pr_check.py ...)", file=sys.stderr)
        return 2

    repo, number = args[0], int(args[1])
    issue = bs.api_get("/repos/%s/issues/%d" % (repo, number))
    if "pull_request" in issue:
        print("%s#%d 是个 PR，不是 issue" % (repo, number), file=sys.stderr)
        return 2

    comments = bs.api_get("/repos/%s/issues/%d/comments" % (repo, number),
                          {"per_page": 100}) or []
    open_prs = paged("/repos/%s/pulls" % repo,
                     {"state": "open", "sort": "created", "direction": "desc"})
    closed_prs = paged("/repos/%s/pulls" % repo,
                       {"state": "closed", "sort": "updated", "direction": "desc"})
    merged = [p for p in closed_prs if p.get("merged_at")]
    rejected = [p for p in closed_prs if not p.get("merged_at")]

    # Re-check with the title you are about to use. An issue title says what
    # is broken; a PR title says how it is fixed, and that is what competes
    # with the other open PRs. traceml #703 merged sixteen minutes before my
    # #704 with a title sharing three words - both honest, one wasted.
    subject = as_title or (issue.get("title") or "")
    hit, why, strength = collision(open_prs, number, subject)
    newcomer = last_newcomer_days(merged)
    batches = closed_batches(rejected)
    me = whoami()
    outsiders = outsiders_merged(merged, me)
    found = claims(comments)
    level, reasons = verdict(issue, hit, why, newcomer, len(merged), batches,
                             me=me, strength=strength, outsiders=outsiders,
                             claim=found[0] if found else None)
    mine = own_prs(open_prs, me)
    level, reasons = warn_own_queue(level, reasons, mine, open_prs)

    data = {
        "repo": repo,
        "number": number,
        "title": issue.get("title"),
        "verdict": level,
        "reasons": reasons,
        "open_prs": len(open_prs),
        "closed_sampled": len(closed_prs),
        "merged_sampled": len(merged),
        "assoc_merged": assoc_counts(merged),
        "newcomer_days": newcomer,
        "outsiders_merged": outsiders,
        "batches": [[l, c, t.isoformat()] for l, c, t in batches[:3]],
        "claims": [{"login": l, "at": t.isoformat() if t else None, "excerpt": e}
                   for l, t, e in found],
        "subject": subject,
        "own_prs": mine,
        "collision": ({"number": hit.get("number"), "why": why,
                       "strength": strength,
                       "author": (hit.get("user") or {}).get("login")}
                      if hit else None),
    }

    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0 if level == "可投" else 1

    print()
    print("%s#%d  %s" % (repo, number, (issue.get("title") or "")[:90]))
    print("=" * 78)
    print("判定：%s" % level)
    for r in reasons:
        print("  · %s" % r)
    print()
    print("看过的东西：开着 PR %d 条 / 关掉 PR %d 条（其中合了 %d 条）"
          % (len(open_prs), len(closed_prs), len(merged)))
    if merged:
        print("  已合 PR 的作者身份：%s" % ", ".join(
            "%s=%d" % kv for kv in sorted(assoc_counts(merged).items(),
                                          key=lambda kv: -kv[1])))
    if newcomer is not None:
        print("  最近一条新人 PR 被合并：%.0f 天前" % newcomer)
    if batches:
        print("  批量被关的记录：%d 个人" % len(batches))
    if found:
        print("  评论里的认领：%d 条（issue 上不显示）" % len(found))
    if as_title:
        print("  碰撞检测用的是你打算用的标题：「%s」" % as_title[:60])
    if mine:
        print("  你自己在这个仓库开着 %d 条 PR" % mine)
    print()
    return 0 if level == "可投" else 1


def _utf8_streams():
    try:
        for stream in (sys.stdout, sys.stderr):
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8", errors="replace")
            else:
                stream.reconfigure(errors="replace")
    except Exception:
        pass


def cli():
    """Console-script entry point: `pr-check OWNER/REPO 123`."""
    _utf8_streams()
    sys.exit(main(sys.argv[1:]))


if __name__ == "__main__":
    _utf8_streams()
    sys.exit(main(sys.argv[1:]))
