"""Tests for pr_check: the three checks that decide whether a PR is worth it."""
import datetime as dt
import os
import sys
import unittest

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
