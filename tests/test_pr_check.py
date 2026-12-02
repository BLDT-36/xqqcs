"""Tests for pr_check: the three checks that decide whether a PR is worth it."""
import datetime as dt
import os
import sys
import io
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import pr_check as pc

NOW = dt.datetime(2026, 11, 30, 12, 0, tzinfo=dt.timezone.utc)


def pr(number, title="", body="", author="someone", assoc="NONE",
       created="2026-11-20T00:00:00Z", merged=None):
    return {
        "number": number,
        "title": title,
        "body": body,
        "user": {"login": author},
        "author_association": assoc,
        "created_at": created,
        "merged_at": merged,
    }


def issue(**kw):
    row = {"state": "open", "assignees": [], "title": "t"}
    row.update(kw)
    return row


class TestKeywords(unittest.TestCase):
    def test_drops_words_that_carry_no_topic(self):
        self.assertEqual([], pc.keywords("Fix the test for the file"))

    def test_keeps_topic_words(self):
        self.assertEqual(["track", "record"], pc.keywords("Track-record rule"))

    def test_short_words_are_ignored(self):
        self.assertEqual([], pc.keywords("a b c d"))


class TestCollision(unittest.TestCase):
    def test_pr_that_names_the_issue_is_a_collision(self):
        prs = [pr(1080, "fix(contrib): raise UnknownHashTypeException",
                  "Fixes #1075.")]
        hit, why, _strength = pc.collision(prs, 1075, "from_composite_str raises AttributeError")
        self.assertIsNotNone(hit)
        self.assertEqual(1080, hit["number"])
        self.assertIn("1075", why)

    def test_issue_url_is_a_collision(self):
        prs = [pr(7, "typo", "see https://github.com/o/r/issues/42")]
        hit, _why, _strength = pc.collision(prs, 42, "unrelated")
        self.assertEqual(7, hit["number"])

    def test_issue_1075_does_not_match_issue_107(self):
        # `#107` is a prefix of `#1075`; a naive substring test collides them
        prs = [pr(9, "fix", "Closes #107.")]
        hit, _why, _strength = pc.collision(prs, 1075, "whatever")
        self.assertIsNone(hit)

    def test_two_topic_words_is_a_collision(self):
        prs = [pr(11, "make track record tests sensitive again")]
        hit, why, _strength = pc.collision(prs, 149, "The track-record rule's test can't fail")
        self.assertIsNotNone(hit)
        self.assertIn("track", why)

    def test_one_shared_word_is_not_a_collision(self):
        prs = [pr(12, "add a track padding helper")]
        hit, _why, _strength = pc.collision(prs, 149, "The track-record rule's test can't fail")
        self.assertIsNone(hit)

    def test_body_vocabulary_alone_is_not_a_collision(self):
        # paraspell #2733 vs #2740: the body talks about "swap" and so does the
        # issue, but the PR closes a different issue entirely
        prs = [pr(2740, "fix(sdk-core): validate amount before getExchangeFee",
                  "Closes #2739. Touches swap, exchange fee, chain, amount.")]
        hit, _why, _strength = pc.collision(
            prs, 2733,
            '[Bug bounty] Swap: docs still use the removed "Dex" exchange names')
        self.assertIsNone(hit)

    def test_unrelated_pr_is_not_a_collision(self):
        prs = [pr(13, "bump ruff to 0.8.1")]
        hit, _why, _strength = pc.collision(prs, 149, "The track-record rule's test can't fail")
        self.assertIsNone(hit)


class TestNewcomer(unittest.TestCase):
    def test_only_first_time_values_count(self):
        merged = [
            pr(1, assoc="NONE", merged="2026-11-28T00:00:00Z"),
            pr(2, assoc="MEMBER", merged="2026-11-27T00:00:00Z"),
            pr(3, assoc="CONTRIBUTOR", merged="2026-11-26T00:00:00Z"),
        ]
        # NONE is not proof of a newcomer - core devs show up as NONE
        self.assertIsNone(pc.last_newcomer_days(merged, NOW))

    def test_first_time_contributor_is_found(self):
        merged = [pr(1, assoc="FIRST_TIME_CONTRIBUTOR", merged="2026-11-20T00:00:00Z")]
        self.assertAlmostEqual(10.5, pc.last_newcomer_days(merged, NOW), places=1)

    def test_first_timer_counts_too(self):
        merged = [pr(1, assoc="FIRST_TIMER", merged="2026-11-29T00:00:00Z")]
        self.assertAlmostEqual(1.5, pc.last_newcomer_days(merged, NOW), places=1)

    def test_newest_wins(self):
        merged = [
            pr(1, assoc="FIRST_TIME_CONTRIBUTOR", merged="2026-01-01T00:00:00Z"),
            pr(2, assoc="FIRST_TIME_CONTRIBUTOR", merged="2026-11-25T00:00:00Z"),
        ]
        self.assertAlmostEqual(5.5, pc.last_newcomer_days(merged, NOW), places=1)


class TestBatches(unittest.TestCase):
    def test_same_day_burst_is_reported(self):
        closed = [pr(n, created="2026-11-18T0%d:00:00Z" % (n % 10), author="burst")
                  for n in range(1, 7)]
        out = pc.closed_batches(closed)
        self.assertEqual("burst", out[0][0])
        self.assertEqual(6, out[0][1])

    def test_four_is_not_a_batch(self):
        closed = [pr(n, created="2026-11-18T0%d:00:00Z" % (n % 10), author="burst")
                  for n in range(1, 5)]
        self.assertEqual([], pc.closed_batches(closed))

    def test_spread_over_weeks_is_not_a_batch(self):
        closed = [pr(n, created="2026-11-%02dT00:00:00Z" % (n + 1), author="slow")
                  for n in range(1, 8)]
        self.assertEqual([], pc.closed_batches(closed))


class TestVerdict(unittest.TestCase):
    def test_collision_is_a_no(self):
        hit = pr(1080)
        level, why = pc.verdict(issue(), hit, "直接引用了 #1075", None, 300, [], strength="ref")
        self.assertEqual("别投", level)
        self.assertIn("1080", why[0])

    def test_weak_collision_is_a_look_not_a_no(self):
        # two shared words is usually the module name: paraspell #2180 "fix(swap):
        # include destination origin fee" vs a docs issue about removed dex names
        hit = pr(2180, "fix(swap): include destination origin fee")
        level, why = pc.verdict(issue(), hit, "标题共用词：swap、exchange",
                                None, 300, [], strength="weak")
        self.assertEqual("三思", level)
        self.assertIn("只是线索", why[0])

    def test_three_shared_words_is_a_no(self):
        hit = pr(500, "make track record tests sensitive")
        level, _ = pc.verdict(issue(), hit, "标题重合：track、record、tests",
                              None, 300, [], strength="strong")
        self.assertEqual("别投", level)

    def test_repo_that_never_merges_newcomers_is_a_warning(self):
        level, why = pc.verdict(issue(), None, "", None, 200, [])
        self.assertEqual("三思", level)
        self.assertTrue(any("没见过外人" in r for r in why))

    def test_thin_sample_is_not_judged(self):
        # 12 merged PRs tell us nothing; do not warn on a repo we barely saw
        level, _ = pc.verdict(issue(), None, "", None, 12, [])
        self.assertEqual("可投", level)

    def test_stale_newcomer_merge_is_a_warning(self):
        level, why = pc.verdict(issue(), None, "", 400.0, 200, [])
        self.assertEqual("三思", level)
        self.assertTrue(any("400 天前" in r for r in why))

    def test_recent_newcomer_merge_passes(self):
        level, _ = pc.verdict(issue(), None, "", 3.0, 200, [])
        self.assertEqual("可投", level)

    def test_closed_issue_is_a_no(self):
        level, _ = pc.verdict(issue(state="closed"), None, "", 3.0, 200, [])
        self.assertEqual("别投", level)

    def test_assignee_is_a_warning(self):
        level, why = pc.verdict(issue(assignees=[{"login": "dudo50"}]), None, "", 3.0, 200, [])
        self.assertEqual("三思", level)
        self.assertIn("dudo50", why[0])

    def test_batch_history_is_a_warning(self):
        batches = [("burst", 24, dt.datetime(2026, 11, 18, tzinfo=dt.timezone.utc))]
        level, why = pc.verdict(issue(), None, "", 3.0, 200, batches)
        self.assertEqual("三思", level)
        self.assertTrue(any("批量" in r for r in why))

    def test_clean_signal_says_so(self):
        level, why = pc.verdict(issue(), None, "", 3.0, 200, [])
        self.assertEqual("可投", level)
        self.assertIn("没查到撞车", why[0])


class TestOutsiders(unittest.TestCase):
    """The number that says whether the door is open at all.

    `FIRST_TIME_CONTRIBUTOR` only exists on a person's first PR.  A repo that
    took someone in six months ago shows zero newcomers and forty contributors,
    so counting newcomers alone calls it closed.
    """

    def test_counts_contributors(self):
        merged = [pr(1, assoc="CONTRIBUTOR", author="alice", merged="2026-11-20T00:00:00Z")]
        self.assertEqual(1, pc.outsiders_merged(merged))

    def test_members_are_not_outsiders(self):
        merged = [pr(1, assoc="MEMBER", author="alice", merged="2026-11-20T00:00:00Z"),
                  pr(2, assoc="OWNER", author="bob", merged="2026-11-20T00:00:00Z"),
                  pr(3, assoc="COLLABORATOR", author="carol", merged="2026-11-20T00:00:00Z")]
        self.assertEqual(0, pc.outsiders_merged(merged))

    def test_counts_none_as_outsider(self):
        merged = [pr(1, assoc="NONE", author="stranger", merged="2026-11-20T00:00:00Z")]
        self.assertEqual(1, pc.outsiders_merged(merged))

    def test_me_is_not_an_outsider(self):
        merged = [pr(1, assoc="CONTRIBUTOR", author="me", merged="2026-11-20T00:00:00Z"),
                  pr(2, assoc="CONTRIBUTOR", author="alice", merged="2026-11-20T00:00:00Z")]
        self.assertEqual(1, pc.outsiders_merged(merged, me="me"))

    def test_one_person_counts_once(self):
        merged = [pr(i, assoc="CONTRIBUTOR", author="alice",
                     merged="2026-11-%02dT00:00:00Z" % (10 + i)) for i in range(1, 6)]
        self.assertEqual(1, pc.outsiders_merged(merged))


class TestDoorVerdict(unittest.TestCase):
    def test_no_outsiders_and_no_newcomers_is_a_stop(self):
        level, why = pc.verdict(issue(), None, "", None, 200, [], outsiders=0)
        self.assertEqual("三思", level)
        self.assertTrue(any("没见过外人" in r for r in why))

    def test_one_outsider_means_the_door_opened(self):
        level, why = pc.verdict(issue(), None, "", None, 200, [], outsiders=1)
        self.assertEqual("可投", level)
        self.assertFalse(any("没见过外人" in r for r in why))

    def test_thin_sample_is_not_judged(self):
        level, why = pc.verdict(issue(), None, "", None, 3, [], outsiders=0)
        self.assertEqual("可投", level)


if __name__ == "__main__":
    unittest.main()


class TestOwnQueue(unittest.TestCase):
    """You are allowed to be the queue; the tool should say so out loud.

    Seven open PRs across three repos reads as a sweep even when each one was
    a separate afternoon, so the count is a fact about how the work lands.
    """

    def test_no_login_means_no_count(self):
        self.assertEqual(0, pc.own_prs([pr(1)], ""))

    def test_only_mine_are_counted(self):
        rows = [pr(1, author="BLDT-36"), pr(2, author="someone"), pr(3, author="BLDT-36")]
        self.assertEqual(2, pc.own_prs(rows, "BLDT-36"))

    def test_two_is_still_fine(self):
        level, reasons = pc.warn_own_queue("可投", [], 2, [pr(1), pr(2)])
        self.assertEqual("可投", level)
        self.assertEqual([], reasons)

    def test_three_gets_a_word(self):
        level, reasons = pc.warn_own_queue("可投", [], 3, [pr(n) for n in range(5)])
        self.assertEqual("三思", level)
        self.assertTrue(any("3 条 PR" in r for r in reasons), reasons)
        self.assertTrue(any("open 共 5 条" in r for r in reasons), reasons)

    def test_a_verdict_that_was_already_no_is_not_softened(self):
        # saying "and also you have three open" on a dead issue is clutter
        level, reasons = pc.warn_own_queue("别投", ["关掉了"], 4, [pr(1)])
        self.assertEqual("别投", level)
        self.assertTrue(any("4 条 PR" in r for r in reasons), reasons)


class TestClaims(unittest.TestCase):
    """A claim lives in the comments; the issue itself looks unclaimed.

    Four of these were missed before this check existed: CycloneDX #1068,
    MisakaNet, traceml #440 and stratum #64 all read as free because the
    assignee list was empty and the timeline showed nothing.
    """

    @staticmethod
    def comment(login, body, at="2026-11-20T10:00:00Z"):
        return {"user": {"login": login}, "body": body, "created_at": at}

    def test_first_person_intent_is_a_claim(self):
        found = pc.claims([self.comment("giovannicozzolongo", "Hi, I can take this.")])
        self.assertEqual(1, len(found))
        self.assertEqual("giovannicozzolongo", found[0][0])

    def test_the_usual_phrasings(self):
        for body in ("I'll take this one",
                     "I would like to work on this",
                     "I'd like to work on this",
                     "I will fix this",
                     "Can I take this?",
                     "Let me handle this",
                     "picking this up",
                     "assign this to me"):
            with self.subTest(body=body):
                self.assertEqual(1, len(pc.claims([self.comment("someone", body)])), body)

    def test_hitting_the_same_bug_is_not_a_claim(self):
        # "I hit this too" is a +1, not a reservation. Scoring it would cry
        # wolf on every busy issue, and the verdict is read as "someone took it".
        for body in ("I hit this too on Windows", "Same here", "+1", "I can confirm this"):
            with self.subTest(body=body):
                self.assertEqual([], pc.claims([self.comment("someone", body)]))

    def test_a_quoted_line_is_not_a_claim(self):
        found = pc.claims([self.comment(
            "maintainer", "> I'll take this\n\nthe claim is stale, go ahead")])
        self.assertEqual([], found)

    def test_an_answer_below_a_quote_still_counts(self):
        found = pc.claims([self.comment("someone", "> thanks\nI can take this one")])
        self.assertEqual(1, len(found))

    def test_a_claim_is_a_look_not_a_verdict(self):
        # the claimer may have walked away: that is what #440 looked like
        claim = ("giovannicozzolongo", pc.parse_iso("2026-11-20T10:00:00Z"), "I can take this")
        level, why = pc.verdict(issue(), None, "", 5.0, 300, [], claim=claim)
        self.assertEqual("三思", level)
        self.assertTrue(any("认领" in r for r in why), why)

    def test_my_own_claim_means_already_submitted(self):
        claim = ("BLDT-36", pc.parse_iso("2026-12-02T14:00:00Z"), "I'll take this")
        level, why = pc.verdict(issue(), None, "", 5.0, 300, [], me="BLDT-36", claim=claim)
        self.assertEqual("已提交", level)

    def test_a_claim_without_a_date_does_not_invent_one(self):
        level, why = pc.verdict(issue(), None, "", 5.0, 300, [], claim=("x", None, "I'll take this"))
        self.assertTrue(any("不详" in r for r in why), why)


class TestPaged(unittest.TestCase):
    """Search answers with {"items": [...]}; the list endpoints answer with an array.

    A search query that only met the list shape came back as silence - the
    caller read an empty result, not an error (#paged).
    """

    def _run(self, responses, cap=300):
        calls = []

        def fake(path, params):
            calls.append(params.get("page"))
            # A page past the supplied ones is a real end of results, not a replay.
            if len(calls) > len(responses):
                return [] if not isinstance(responses[-1], dict) else {"total_count": 0, "items": []}
            return responses[len(calls) - 1]

        with mock.patch.object(pc.bs, "api_get", fake):
            got = pc.paged("/search/issues", {"q": "x"}, cap=cap)
        return got, calls

    def test_search_items_are_collected(self):
        items = [{"number": n} for n in range(1, 4)]
        got, _ = self._run([{"total_count": 3, "items": items}])
        self.assertEqual(got, items)

    def test_a_dict_without_items_is_silence_not_a_crash(self):
        got, _ = self._run([{"total_count": 0}])
        self.assertEqual(got, [])

    def test_plain_arrays_still_work(self):
        items = [{"number": n} for n in range(1, 101)]
        got, _ = self._run([items])
        self.assertEqual(len(got), 100)

    def test_a_short_page_ends_the_walk(self):
        page_one = [{"number": n} for n in range(1, 101)]
        page_two = [{"number": n} for n in range(101, 104)]
        got, calls = self._run([page_one, page_two])
        self.assertEqual(len(got), 103)
        self.assertEqual(calls, [1, 2])

    def test_an_empty_first_page_asks_once(self):
        got, calls = self._run([{"total_count": 0, "items": []}])
        self.assertEqual(got, [])
        self.assertEqual(calls, [1])

class TestAsTitle(unittest.TestCase):
    """The last check before opening a PR uses the title you will actually use.

    traceml #703 was opened sixteen minutes before my #704 and merged first.
    It did say "Fixes #701", so re-running the plain check would have caught
    it; --as-title covers the other half: a rival that never names the issue,
    which the reference check and the issue title both miss.
    """

    def run_main(self, argv):
        def fake_get(path, params=None):
            if path.endswith("/comments"):
                return []
            return {"number": 701, "state": "open", "assignees": [], "comments": 0,
                    "title": "compare: A and B columns round small memory values to the same 0.1 GiB"}

        rival = {"number": 703, "merged_at": None, "created_at": "2026-12-02T05:59:48Z",
                 "title": "Scale sub-GiB Process RSS and System RAM values in compare text",
                 "user": {"login": "musbabaff"}, "author_association": "NONE"}

        def fake_paged(path, params, cap=300):
            return [rival] if params.get("state") == "open" else []

        buf = io.StringIO()
        with mock.patch.object(pc.bs, "api_get", fake_get), \
                mock.patch.object(pc, "paged", fake_paged), \
                mock.patch.object(pc, "whoami", lambda: "me"), \
                mock.patch("sys.stdout", buf):
            code = pc.main(argv)
        return code, buf.getvalue()

    def test_the_issue_title_finds_nothing(self):
        code, out = self.run_main(["owner/repo", "701"])

        self.assertEqual(0, code)
        self.assertIn("可投", out)

    def test_the_title_you_will_use_finds_the_rival(self):
        code, out = self.run_main(["owner/repo", "701", "--as-title",
                                   "Scale compare columns to a unit that fits"])

        self.assertEqual(1, code)
        self.assertIn("703", out)
        self.assertIn("碰撞检测用的是", out)

    def test_json_reports_which_title_was_compared(self):
        code, out = self.run_main(["owner/repo", "701", "--as-title",
                                   "Scale compare columns to a unit that fits", "--json"])

        self.assertEqual(1, code)
        self.assertIn("Scale compare columns to a unit that fits", out)

    def test_the_flag_does_not_leak_into_the_positional_arguments(self):
        # "--as-title value" must not be read as the issue number
        code, out = self.run_main(["owner/repo", "701", "--as-title", "some title"])

        self.assertIn("701", out)
        self.assertNotIn("some", out.split("用的标题")[0])
