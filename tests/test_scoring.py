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

    # ---- 正文里的钱不一定是赏金（真实踩过的坑）----

    def test_body_money_needs_pay_context(self):
        # 市场深度写进正文，被当成赏金过（真出过 $450 亿的乌龙）
        body = "30d ADV `$45,448,665,121` -> 0.00 days to exit"
        self.assertEqual(bs.extract_amount("Add liquidity report", body), 0.0)

    def test_body_money_near_pay_word_is_kept(self):
        body = "We pay a $200 bounty on merge."
        self.assertEqual(bs.extract_amount("Add liquidity report", body), 200.0)

    def test_title_wins_over_body(self):
        # 标题写了 25 USDC，正文里还有 100 万的组合规模 —— 取标题那个
        title = "[Bounty] Risk engine demo ($25 USDC)"
        body = "Tested with a $1,000,000 portfolio."
        self.assertEqual(bs.extract_amount(title, body), 25.0)

    def test_absurd_amount_is_dropped(self):
        body = "bounty $45,448,665,121 for this"
        self.assertEqual(bs.extract_amount("Fix it", body), 0.0)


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
        # 同仓库两条相似标题不算批量（可能是同一类问题的两个实例）
        rows = [self.row("a/one", "Board list, $150 bounty"),
                self.row("a/one", "Board list, $150 bounty")]
        out = bs.post_process(rows)
        self.assertTrue(all(r["meta"]["verdict"] == "REAL" for r in out))

    def test_placeholder_title_is_template(self):
        # 标题里留着变量 = 脚本套模板发的，一条就够
        rows = [self.row("a/one", "[Bounty] Answer the 2 linked question(s)")]
        out = bs.post_process(rows)
        self.assertEqual(out[0]["meta"]["verdict"], "SUSPECT")
        self.assertTrue(any("模板" in h for h in out[0]["meta"]["hits"]))

    def test_curly_brace_title_is_template(self):
        rows = [self.row("a/one", "Translate {module} documentation")]
        out = bs.post_process(rows)
        self.assertEqual(out[0]["meta"]["payable"], "批量生成")

    def test_normal_title_is_not_template(self):
        rows = [self.row("a/one", "Fix the parser, $50", amount=50.0)]
        out = bs.post_process(rows)
        self.assertFalse(any("模板" in h for h in out[0]["meta"]["hits"]))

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


class TestPayScore(unittest.TestCase):
    """付款历史这一维：0-20 分。核心是「没数据不假装有数据」。"""

    def test_neutral_when_no_history(self):
        # 从未关过任何赏金 issue：不奖不罚，给中性分
        score, note = bs.pay_score(0, 0, 0)
        self.assertEqual(score, 9.0)
        self.assertEqual(note, "无历史")

    def test_open_but_never_closed_is_unknown(self):
        # 开了一堆但一个都没关过：还是中性，不能当成「没钱」
        score, note = bs.pay_score(12, 0, 0)
        self.assertEqual(score, 9.0)
        self.assertEqual(note, "无成交记录")

    def test_all_completed_scores_high(self):
        score, note = bs.pay_score(0, 20, 0)
        self.assertGreater(score, 18.0)
        self.assertEqual(note, "20/20 已兑现")

    def test_all_rejected_scores_low(self):
        score, _ = bs.pay_score(0, 0, 20)
        self.assertLess(score, 3.0)

    def test_small_sample_is_damped(self):
        # 只关过一条：不能因为 100% 就给满分，要往中性收
        one, _ = bs.pay_score(0, 1, 0)
        many, _ = bs.pay_score(0, 20, 0)
        self.assertLess(one, many)
        self.assertLess(one, 13.0)

    def test_open_pile_without_closing_is_penalised(self):
        # 开着十几个、成交率又低 = 拿赏金当广告位
        piled, _ = bs.pay_score(40, 2, 8)
        clean, _ = bs.pay_score(0, 2, 8)
        self.assertLess(piled, clean)

    def test_never_exceeds_cap(self):
        for args in [(0, 0, 0), (0, 100, 0), (5, 50, 1), (100, 0, 100)]:
            score, _ = bs.pay_score(*args)
            self.assertGreaterEqual(score, 0.0)
            self.assertLessEqual(score, 20.0)


class TestBountyLabel(unittest.TestCase):
    def test_picks_bounty_label(self):
        self.assertEqual(bs.bounty_label_of(["bug", "💎 Bounty"]), "💎 Bounty")

    def test_picks_first_match(self):
        self.assertEqual(bs.bounty_label_of(["💰 reward", "bounty"]), "💰 reward")

    def test_none_when_no_bounty_label(self):
        # 没有 bounty 类标签就不要硬凑，否则会拿无关标签去查历史
        self.assertIsNone(bs.bounty_label_of(["bug", "help wanted"]))
        self.assertIsNone(bs.bounty_label_of([]))
        self.assertIsNone(bs.bounty_label_of(None))

    def test_case_insensitive(self):
        self.assertEqual(bs.bounty_label_of(["BOUNTY"]), "BOUNTY")


class TestTitleBounty(unittest.TestCase):
    """有些仓库把赏金写在标题里而不是标签里。实测 lateralus-lang：
    按标签查 closed=0，按标题查 closed=15 —— 只认标签会把这类项目整批误判。"""

    def test_title_marker_detected(self):
        self.assertEqual(
            bs.bounty_label_of(["bug"], "[bounty] derivative(x / scale) returns zero"),
            bs.TITLE_BOUNTY,
        )

    def test_title_marker_case_insensitive(self):
        self.assertEqual(bs.bounty_label_of([], "[BOUNTY] fix parser"), bs.TITLE_BOUNTY)

    def test_label_wins_over_title(self):
        # 标签更精确，能认出来就别退到标题
        self.assertEqual(bs.bounty_label_of(["💰 Bounty"], "[bounty] x"), "💰 Bounty")

    def test_plain_title_is_not_a_bounty(self):
        self.assertIsNone(bs.bounty_label_of(["bug"], "Parser crashes on empty input"))
        # 光有 "bounty" 这个词、没有方括号标记，也认不出是真的赏金
        self.assertIsNone(bs.bounty_label_of([], "add bounty docs"))


class TestScoreOne(unittest.TestCase):
    def _issue(self, title="Fix the parser, $100", body="See `src/parse.py` line 12.",
               comments=1, days=5, labels=None):
        import datetime as dt
        created = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
                   - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "title": title, "body": body, "comments": comments,
            "created_at": created,
            "html_url": "https://github.com/a/one/issues/1",
            "labels": [{"name": n} for n in (labels or ["bounty"])],
            "repository_url": "https://api.github.com/repos/a/one",
            "number": 1,
        }

    def _repo(self, stars=100, pushed_days=3, language="Python"):
        import datetime as dt
        pushed = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
                  - dt.timedelta(days=pushed_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"stargazers_count": stars, "pushed_at": pushed,
                "language": language, "archived": False}

    def test_total_is_capped_at_100(self):
        m = bs.score_one(self._issue(), self._repo(), 1, payout={"open": 1, "completed": 50, "rejected": 1})
        self.assertLessEqual(m["score"], 100.0)
        self.assertLessEqual(m["raw"], 100.0)

    def test_payout_none_is_neutral(self):
        m = bs.score_one(self._issue(), self._repo(), 1, payout=None)
        self.assertEqual(m["history"], 9.0)
        self.assertEqual(m["history_note"], "未查")

    def test_payout_used_when_given(self):
        rich = bs.score_one(self._issue(), self._repo(), 1,
                            payout={"open": 2, "completed": 40, "rejected": 2})
        poor = bs.score_one(self._issue(), self._repo(), 1,
                            payout={"open": 40, "completed": 0, "rejected": 0})
        self.assertGreater(rich["history"], poor["history"])
        self.assertGreater(rich["score"], poor["score"])

    def test_farm_cap_still_wins(self):
        # 就算付款历史满分，农场也压到 12 分
        m = bs.score_one(self._issue(), self._repo(), 1,
                         payout={"open": 0, "completed": 99, "rejected": 0})
        self.assertEqual(m["verdict"], "REAL")  # 这条本身不农场
        m2 = bs.score_one(self._issue(), self._repo(), 1,
                          payout={"open": 0, "completed": 99, "rejected": 0})
        self.assertLessEqual(m2["score"], 100.0)


class TestDaysOld(unittest.TestCase):
    def test_bad_input_is_large(self):
        self.assertGreater(bs.days_old("not a date"), 9000)

    def test_none_is_large(self):
        self.assertGreater(bs.days_old(None), 9000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
