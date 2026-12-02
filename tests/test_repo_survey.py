"""Tests for `repo_survey` — the wiring, not the pieces.

`repo_survey` is the only place that answers two questions at once ("does this
repo take outside work" / "is anything here free to pick up"), so a regression
in the wiring would quietly turn a welcoming repo into "don't bother".  The
network is replaced with a canned response; everything else runs for real.
"""

import io
import unittest
from unittest import mock

import pr_check as pc


def pr(number, title, login="someone", assoc="CONTRIBUTOR", merged=True, days_ago=10):
    from datetime import datetime, timedelta, timezone

    created = datetime(2026, 11, 1, tzinfo=timezone.utc) - timedelta(days=days_ago)
    return {
        "number": number,
        "title": title,
        "merged_at": created.isoformat() if merged else None,
        "created_at": created.isoformat(),
        "user": {"login": login},
        "author_association": assoc,
    }


def issue(number, title, labels=("good first issue",), assignees=(), comments=0):
    return {
        "number": number,
        "title": title,
        "state": "open",
        "created_at": "2026-11-20T00:00:00+00:00",
        "labels": [{"name": name} for name in labels],
        "assignees": [{"login": who} for who in assignees],
        "comments": comments,
    }


def survey(merged_prs, open_prs=(), issues=(), me="me"):
    """Run repo_survey with the network replaced by these lists."""

    def fake_paged(path, params, cap=300):
        if path.endswith("/pulls"):
            return list(open_prs) if params.get("state") == "open" else list(merged_prs)
        return list(issues)

    with mock.patch.object(pc, "paged", fake_paged), \
            mock.patch.object(pc, "whoami", lambda: me):
        return pc.repo_survey("owner/repo", label="good first issue")


def crowd(n, assoc="CONTRIBUTOR", merged=True):
    """`n` merged PRs from `n` different outsiders."""
    return [pr(1000 + i, "unrelated change %d" % i, login="person%d" % i,
               assoc=assoc, merged=merged, days_ago=i) for i in range(n)]


class TestDoor(unittest.TestCase):
    """Is the door open, regardless of what is in the queue today."""

    def test_no_outsider_in_a_large_sample_means_closed(self):
        result = survey(crowd(60, assoc="MEMBER"))

        self.assertEqual("关着", result["door"])
        self.assertIn("没有一个外人", result["why_door"])

    def test_one_or_two_outsiders_is_a_narrow_door(self):
        result = survey(crowd(60, assoc="MEMBER") + crowd(2))

        self.assertEqual("很窄", result["door"])
        self.assertIn("只有 2 个外人", result["why_door"])

    def test_three_outsiders_is_already_an_open_door(self):
        # The boundary sits between two and three; without this case the
        # narrow/open line can drift to three or four unnoticed.
        result = survey(crowd(60, assoc="MEMBER") + crowd(3))

        self.assertEqual("开着", result["door"])

    def test_more_than_two_outsiders_is_an_open_door(self):
        result = survey(crowd(60, assoc="MEMBER") + crowd(7))

        self.assertEqual("开着", result["door"])
        self.assertIn("有 7 个外人", result["why_door"])

    def test_a_thin_sample_says_so_instead_of_guessing(self):
        result = survey(crowd(5))

        self.assertEqual("不知道", result["door"])
        self.assertIn("不够判断", result["why_door"])

    def test_i_do_not_count_as_an_outsider(self):
        # The one outsider is me; that must not make the door look open.
        mine = [pr(2000, "my own change", login="me", assoc="CONTRIBUTOR")]
        result = survey(crowd(60, assoc="MEMBER") + mine)

        self.assertEqual("关着", result["door"])


class TestCall(unittest.TestCase):
    """What is actually free to pick up, regardless of the door."""

    def test_a_clean_candidate_is_worth_taking(self):
        result = survey(crowd(60, assoc="MEMBER") + crowd(5),
                        issues=[issue(1, "The parser drops the last line")])

        self.assertEqual("可以动手", result["call"])
        self.assertEqual(1, len(result["free"]))
        self.assertIn("1 条候选里有 1 条没查出事", result["why_call"])

    def test_no_issues_at_all_is_its_own_answer(self):
        result = survey(crowd(60, assoc="MEMBER") + crowd(5))

        self.assertEqual("没有候选", result["call"])
        self.assertIn("没取到这个标签下的 issue", result["why_call"])

    def test_a_taken_candidate_leaves_nothing_to_pick_up(self):
        # An open PR whose title matches, so the only candidate collides.
        taken = pr(900, "The parser drops the last line", login="other", merged=False)
        result = survey(crowd(60, assoc="MEMBER") + crowd(5),
                        open_prs=[taken],
                        issues=[issue(1, "The parser drops the last line")])

        self.assertEqual("这轮没活", result["call"])
        self.assertEqual([], result["free"])

    def test_a_closed_door_says_dont_bother_when_nothing_is_free(self):
        taken = pr(900, "The parser drops the last line", login="other", merged=False)
        result = survey(crowd(60, assoc="MEMBER"),  # no outsiders at all
                        open_prs=[taken],
                        issues=[issue(1, "The parser drops the last line")])

        self.assertEqual("别碰", result["call"])
        self.assertIn("不收外人", result["why_call"])

    def test_a_templated_candidate_is_not_free(self):
        # Three issues of one shape: a generator, not three tasks.
        issues = [
            issue(1, "Document privacy notes for alpha"),
            issue(2, "Document privacy notes for beta"),
            issue(3, "Document privacy notes for gamma"),
        ]
        result = survey(crowd(60, assoc="MEMBER") + crowd(5), issues=issues)

        self.assertEqual(3, result["templated"])
        self.assertEqual([], result["free"])


class TestReport(unittest.TestCase):
    def test_the_warning_line_mentions_the_generator(self):
        result = survey(crowd(60, assoc="MEMBER") + crowd(5),
                        issues=[issue(i, "Document privacy notes for %s" % n)
                                for i, n in enumerate(["alpha", "beta", "gamma"], 1)])

        with mock.patch("sys.stdout") as out:
            pc.render_survey(result)

        printed = "".join(str(c.args[0]) for c in out.write.call_args_list if c.args)
        self.assertIn("生成器", printed)


if __name__ == "__main__":
    unittest.main()

class TestUnreadComments(unittest.TestCase):
    """This mode does not read threads, so it should not read as if it had."""

    def test_a_free_issue_with_comments_says_they_were_not_read(self):
        result = survey(crowd(60), issues=[issue(7, "a small fix", comments=4)])

        row = result["issues"][0]
        self.assertEqual("可投", row["level"])
        self.assertTrue(any("没读" in r for r in row["reasons"]), row["reasons"])

    def test_a_quiet_issue_gets_no_such_note(self):
        result = survey(crowd(60), issues=[issue(8, "another small fix", comments=0)])

        row = result["issues"][0]
        self.assertFalse(any("没读" in r for r in row["reasons"]), row["reasons"])

    def test_an_issue_that_already_failed_is_not_told_about_comments(self):
        # it is already a no; noise about unread threads would be clutter
        result = survey(crowd(60), issues=[issue(9, "taken", assignees=("who",), comments=6)])

        row = result["issues"][0]
        self.assertEqual("三思", row["level"])
        self.assertFalse(any("没读" in r for r in row["reasons"]), row["reasons"])

    def test_the_note_reaches_the_printed_report(self):
        # a caveat that only exists in --json is a caveat nobody reads
        result = survey(crowd(60), issues=[issue(11, "a small fix", comments=3)])
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            pc.render_survey(result)

        self.assertIn("条评论没读", buf.getvalue())
