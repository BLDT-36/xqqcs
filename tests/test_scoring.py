#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bounty_scout 的单元测试。只用标准库，不联网。

    python -m unittest discover -s tests -v
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bounty_scout as bs


class TestExtractAmount(unittest.TestCase):
    def test_dollar_prefix(self):
        self.assertEqual(bs.extract_amount("Fix login, $150 bounty", ""), 150.0)

    def test_usd_suffix(self):
        self.assertEqual(bs.extract_amount("Fix login, 200 USD", ""), 200.0)

    def test_thousands_separator(self):
        self.assertEqual(bs.extract_amount("$1,250 for the migration", ""), 1250.0)

    def test_eth_converted(self):
        self.assertEqual(bs.extract_amount("0.1 ETH", ""), 300.0)

    def test_body_is_searched_too(self):
        self.assertEqual(bs.extract_amount("Fix login", "We pay $80 on merge."), 80.0)

    def test_takes_the_largest(self):
        self.assertEqual(bs.extract_amount("$10 now, $500 total", ""), 500.0)

    def test_no_amount(self):
        self.assertEqual(bs.extract_amount("Improve docs", ""), 0.0)

    def test_none_body(self):
        self.assertEqual(bs.extract_amount("Nothing here", None), 0.0)


class TestClassify(unittest.TestCase):
    def test_clean_issue_is_real(self):
        verdict, hits = bs.classify("acme/real-project", "Refactor the parser.", "", 1, False)
        self.assertEqual(verdict, "REAL")
        self.assertEqual(hits, [])

    def test_testish_repo_name_is_suspect(self):
        verdict, hits = bs.classify("acme/bounty-pipeline-e2e", "x", "", 1, False)
        self.assertEqual(verdict, "SUSPECT")
        self.assertIn("仓库名像测试仓", hits)

    def test_two_signals_are_farm(self):
        verdict, hits = bs.classify("acme/mock-lib", "x", "automated", 1, False)
        self.assertEqual(verdict, "FARM")
        self.assertGreaterEqual(len(hits), 2)

    def test_faucet_phrase_flags(self):
        _, hits = bs.classify("acme/thing", "Paid in test ETH from a faucet.", "", 1, False)
        self.assertIn("正文排除词", hits)

    def test_many_siblings_flags(self):
        _, hits = bs.classify("acme/thing", "x", "", 12, False)
        self.assertTrue(any("并行" in h for h in hits))

    def test_archived_flags(self):
        _, hits = bs.classify("acme/thing", "x", "", 1, True)
        self.assertIn("仓库已归档", hits)


class TestTitleSignature(unittest.TestCase):
    def test_numbers_are_ignored(self):
        self.assertEqual(bs._sig("Answer the 2 linked question(s)"),
                         bs._sig("Answer the 3 linked question(s)"))

    def test_different_wording_differs(self):
        self.assertNotEqual(bs._sig("Fix the parser"), bs._sig("Add a parser"))

    def test_empty_is_safe(self):
        self.assertEqual(bs._sig(None), "")


class TestPostProcess(unittest.TestCase):
    @staticmethod
    def row(repo, title, score=60.0, verdict="REAL", amount=0.0, payable="看合并"):
        return {
            "title": title,
            "repo": repo,
            "number": 1,
            "url": "",
            "meta": {
                "score": score,
                "verdict": verdict,
                "payable": payable,
                "amount": amount,
                "comments": 0,
                "age_days": 1.0,
                "lang": "Python",
                "stars": 10,
                "hits": [],
            },
        }

    def test_cross_repo_duplicate_is_downgraded(self):
        rows = [self.row("a/one", "Board list, $150 bounty"),
                self.row("b/two", "Board list, $150 bounty")]
        out = bs.post_process(rows)
        self.assertTrue(all(r["meta"]["verdict"] == "SUSPECT" for r in out))
        self.assertTrue(all(r["meta"]["score"] <= 25.0 for r in out))
        self.assertTrue(any("跨仓库重复" in h for r in out for h in r["meta"]["hits"]))

    def test_same_repo_batch_is_downgraded(self):
        rows = [self.row("a/one", "Answer the 2 linked question(s)"),
                self.row("a/one", "Answer the 3 linked question(s)"),
                self.row("a/one", "Answer the 4 linked question(s)")]
        out = bs.post_process(rows)
        self.assertTrue(all(r["meta"]["verdict"] == "SUSPECT" for r in out))
        self.assertTrue(all(r["meta"]["payable"] == "批量生成" for r in out))

    def test_two_in_one_repo_is_not_a_batch(self):
        rows = [self.row("a/one", "Answer the 2 linked question(s)"),
                self.row("a/one", "Answer the 3 linked question(s)")]
        out = bs.post_process(rows)
        self.assertTrue(all(r["meta"]["verdict"] == "REAL" for r in out))

    def test_token_bounty_is_zeroed(self):
        rows = [self.row("a/one", "[BOUNTY: 2,500 EQX] Connect the DEX", amount=2500.0)]
        out = bs.post_process(rows)
        self.assertEqual(out[0]["meta"]["amount"], 0.0)
        self.assertEqual(out[0]["meta"]["verdict"], "SUSPECT")

    def test_usdc_bounty_is_kept(self):
        rows = [self.row("a/one", "[BOUNTY: 300 USDC] Fix the bridge", amount=300.0)]
        out = bs.post_process(rows)
        self.assertEqual(out[0]["meta"]["amount"], 300.0)
        self.assertEqual(out[0]["meta"]["verdict"], "REAL")

    def test_clean_row_untouched(self):
        rows = [self.row("a/one", "Fix the parser, $50", amount=50.0)]
        out = bs.post_process(rows)
        self.assertEqual(out[0]["meta"]["score"], 60.0)
        self.assertEqual(out[0]["meta"]["verdict"], "REAL")


class TestDaysOld(unittest.TestCase):
    def test_bad_input_is_large(self):
        self.assertGreater(bs.days_old("not a date"), 9000)

    def test_none_is_large(self):
        self.assertGreater(bs.days_old(None), 9000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
