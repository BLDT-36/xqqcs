"""Tests for the repo-level title-template check."""

import unittest

import pr_check as pc


def issue(number, title):
    return {"number": number, "title": title}


class TestTitleStem(unittest.TestCase):
    def test_it_keeps_the_first_four_words(self):
        self.assertEqual(
            "document privacy notes for",
            pc.title_stem("Document privacy notes for alpha"),
        )

    def test_a_slash_becomes_a_separator_not_part_of_a_word(self):
        # The farm titles look like "Document privacy/data-handling notes for X",
        # so the slash splits words rather than gluing them together.
        self.assertEqual(
            "document privacy data handling",
            pc.title_stem("Document privacy/data-handling notes for alpha"),
        )

    def test_numbers_and_punctuation_do_not_split_a_family(self):
        self.assertEqual(
            pc.title_stem("Add unit tests for parser"),
            pc.title_stem("add unit-tests for: parser!"),
        )

    def test_an_empty_title_has_no_stem(self):
        self.assertEqual("", pc.title_stem(""))
        self.assertEqual("", pc.title_stem(None))


class TestTemplatedTitles(unittest.TestCase):
    def test_three_of_the_same_shape_are_flagged(self):
        issues = [
            issue(1, "Document privacy notes for alpha"),
            issue(2, "Document privacy notes for beta"),
            issue(3, "Document privacy notes for gamma"),
        ]

        flagged = pc.templated_titles(issues)

        self.assertEqual({1: 3, 2: 3, 3: 3}, flagged)

    def test_two_of_the_same_shape_are_not_flagged(self):
        issues = [
            issue(1, "Document privacy notes for alpha"),
            issue(2, "Document privacy notes for beta"),
        ]

        self.assertEqual({}, pc.templated_titles(issues))

    def test_unrelated_titles_are_not_flagged(self):
        issues = [
            issue(1, "SSH commands leave twenty connections open"),
            issue(2, "Approval TTL cannot be configured"),
            issue(3, "Threat detector misses sudo failures"),
        ]

        self.assertEqual({}, pc.templated_titles(issues))

    def test_a_version_number_keeps_separate_upgrades_apart(self):
        # Digits stay in the stem on purpose.  Without them these three become
        # "upgrade django to", which is one family -- but they are three
        # different tasks, and a warning nobody can trust is worse than none.
        issues = [
            issue(1, "Upgrade Django 3 to 4"),
            issue(2, "Upgrade Django 4 to 5"),
            issue(3, "Upgrade Django 5 to 6"),
        ]

        self.assertEqual({}, pc.templated_titles(issues))

    def test_a_family_and_a_lone_issue_are_told_apart(self):
        issues = [
            issue(1, "Document privacy notes for alpha"),
            issue(2, "Document privacy notes for beta"),
            issue(3, "Document privacy notes for gamma"),
            issue(4, "SSH commands leave twenty connections open"),
        ]

        flagged = pc.templated_titles(issues)

        self.assertEqual({1: 3, 2: 3, 3: 3}, flagged)
        self.assertNotIn(4, flagged)


class TestSoftenTemplated(unittest.TestCase):
    def test_a_templated_candidate_is_moved_to_think_twice(self):
        level, reasons = pc.soften_templated("可投", ["没查到撞车"], 4)

        self.assertEqual("三思", level)
        self.assertEqual("同仓库另有 3 条同模板标题，先确认这不是批量铺的任务", reasons[0])
        # The old reason is kept behind the new one rather than replaced.
        self.assertIn("没查到撞车", reasons)

    def test_an_untemplated_candidate_is_left_alone(self):
        level, reasons = pc.soften_templated("可投", ["没查到撞车"], 0)

        self.assertEqual("可投", level)
        self.assertEqual(["没查到撞车"], reasons)

    def test_a_candidate_already_blocked_keeps_its_verdict(self):
        # "别投" is a stronger answer than "三思"; a template must not soften it.
        level, reasons = pc.soften_templated("别投", ["#12 已经在做"], 4)

        self.assertEqual("别投", level)
        self.assertEqual(["#12 已经在做"], reasons)


if __name__ == "__main__":
    unittest.main()
