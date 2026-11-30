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


def verdict(issue, collision_pr, why, newcomer_days, merged_sample, batches,
            me="", strength="ref"):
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

    if merged_sample >= 50:
        if newcomer_days is None:
            reasons.append(
                "最近 %d 条已合 PR 里，没有一条来自新人 —— 这批合并记录里没见过外人"
                % merged_sample)
            level = "三思"
        elif newcomer_days > 120:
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
    """Collect up to `cap` items, 100 per request."""
    out, page = [], 1
    while len(out) < cap:
        batch = bs.api_get(path, dict(params, per_page=100, page=page))
        if not isinstance(batch, list) or not batch:
            break
        out.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return out[:cap]


def main(argv):
    args = [a for a in argv if not a.startswith("-")]
    as_json = "--json" in argv
    if len(args) != 2 or "/" not in args[0]:
        print("usage: python pr_check.py OWNER/REPO ISSUE_NUMBER [--json]",
              file=sys.stderr)
        return 2

    repo, number = args[0], int(args[1])
    issue = bs.api_get("/repos/%s/issues/%d" % (repo, number))
    if "pull_request" in issue:
        print("%s#%d 是个 PR，不是 issue" % (repo, number), file=sys.stderr)
        return 2

    open_prs = paged("/repos/%s/pulls" % repo,
                     {"state": "open", "sort": "created", "direction": "desc"})
    closed_prs = paged("/repos/%s/pulls" % repo,
                       {"state": "closed", "sort": "updated", "direction": "desc"})
    merged = [p for p in closed_prs if p.get("merged_at")]
    rejected = [p for p in closed_prs if not p.get("merged_at")]

    hit, why, strength = collision(open_prs, number, issue.get("title") or "")
    newcomer = last_newcomer_days(merged)
    batches = closed_batches(rejected)
    level, reasons = verdict(issue, hit, why, newcomer, len(merged), batches,
                             me=whoami(), strength=strength)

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
        "batches": [[l, c, t.isoformat()] for l, c, t in batches[:3]],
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
    print()
    return 0 if level == "可投" else 1


if __name__ == "__main__":
    try:
        for stream in (sys.stdout, sys.stderr):
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8", errors="replace")
            else:
                stream.reconfigure(errors="replace")
    except Exception:
        pass
    sys.exit(main(sys.argv[1:]))
