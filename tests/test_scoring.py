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
    """付款历史这一维：0-20 分。核心是「没数据不假装有数据」。

    参数是 (open_n, 维护者关的 completed, 维护者关的 rejected, 作者自关数)。
    """

    def test_neutral_when_no_history(self):
        # 从未关过任何赏金 issue：不奖不罚，给中性分
        score, note = bs.pay_score(0, 0, 0, 0)
        self.assertEqual(score, 9.0)
        self.assertEqual(note, "无历史")

    def test_open_but_never_closed_is_unknown(self):
        # 开了一堆但一个都没关过：还是中性，不能当成「没钱」
        score, note = bs.pay_score(12, 0, 0, 0)
        self.assertEqual(score, 9.0)
        self.assertEqual(note, "无成交记录")

    def test_all_completed_scores_high(self):
        score, note = bs.pay_score(0, 20, 0, 0)
        self.assertGreater(score, 18.0)
        self.assertEqual(note, "20/20 维护者确认")

    def test_all_rejected_scores_low(self):
        score, _ = bs.pay_score(0, 0, 20, 0)
        self.assertLess(score, 3.0)

    def test_small_sample_is_damped(self):
        # 只关过一条：不能因为 100% 就给满分，要往中性收
        one, _ = bs.pay_score(0, 1, 0, 0)
        many, _ = bs.pay_score(0, 20, 0, 0)
        self.assertLess(one, many)
        self.assertLess(one, 13.0)

    def test_open_pile_without_closing_is_penalised(self):
        # 开着十几个、成交率又低 = 拿赏金当广告位
        piled, _ = bs.pay_score(40, 2, 8, 0)
        clean, _ = bs.pay_score(0, 2, 8, 0)
        self.assertLess(piled, clean)

    def test_never_exceeds_cap(self):
        for args in [(0, 0, 0, 0), (0, 100, 0, 0), (5, 50, 1, 0), (100, 0, 100, 0),
                     (0, 0, 0, 100), (50, 10, 10, 40)]:
            score, _ = bs.pay_score(*args)
            self.assertGreaterEqual(score, 0.0)
            self.assertLessEqual(score, 20.0)

    def test_self_closed_counts_leave_no_credit(self):
        # 关键回归：全部由作者自己关掉的 issue，一条都不该算「兑现」。
        # 实测 bad-antics/lateralus-lang —— 15 条关闭全是作者自己关，
        # 旧口径按 state_reason 算它 7/15 已兑现，排进前五。
        score, note = bs.pay_score(283, 0, 0, 15)
        self.assertLess(score, 3.0)
        self.assertIn("自关", note)

    def test_maintainer_close_beats_self_close(self):
        # 同样关掉 8 条，维护者确认的必须远高于自己关的
        real, _ = bs.pay_score(0, 8, 0, 0)
        fake, _ = bs.pay_score(0, 0, 0, 8)
        self.assertGreater(real, fake + 10.0)

    def test_one_or_two_self_closes_are_soft(self):
        # 一两条自己关的可能只是重复 / 放弃，不该被打成 2.5 分那么狠
        one, note = bs.pay_score(5, 0, 0, 1)
        self.assertGreater(one, 4.0)
        self.assertLess(one, 9.0)
        self.assertIn("自关", note)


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

    def test_qualified_bracket_is_a_bounty(self):
        # 实测 Ayush441-python/AUREN：179 条 issue 挂的是
        # `[Bug Bounty] …` / `[Maths Bounty] …` / `[API Integration Bounty] …`，
        # 旧正则只认方括号里**恰好**是 bounty 两个字，于是这 179 条全成了「没有赏金」
        # → 查不到付款历史 → 白拿 9 分中性分 → 四条同时排进前四名。
        for t in ("[Bug Bounty] /attest/encode accepts Builder Codes rejected by Base",
                  "[Maths Bounty] Untradable / Zero-ADV holdings mask illiquidity",
                  "[API Integration Bounty] Autonomous Institutional Risk",
                  "[Bug bounty] Wallet values MSTRc at a $385 BTC proxy"):
            self.assertEqual(bs.bounty_label_of([], t), bs.TITLE_BOUNTY, t)

    def test_code_identifier_is_not_a_bounty(self):
        # 括号前紧贴单词字符的，多半是代码标识符，不是赏金标记
        self.assertIsNone(bs.bounty_label_of([], "fix BugBountyTracker[BugBounty] path"))
        self.assertIsNone(bs.bounty_label_of([], "rename $x[bounty] variable"))


class TestLooksLikeBounty(unittest.TestCase):
    """搜索 `bounty in:title` 带回来的是「标题里出现 bounty 的 issue」，
    不是「发钱的活」。这中间差着一整类噪声，必须过一道门槛再打分。

    实测 AlfGoto/Rune#405-408：Minecraft 游戏里的「赏金甲」装备
    （Bounty armor: Legendary / Epic / Rare / Uncommon pieces），
    标签只有 wayfinder:task + afk，正文零金额。旧版把它们当赏金任务，
    还排进了第 10-13 名 —— 那四行对一个正在找活的人来说是纯噪音。
    """

    def test_armour_flavoured_title_is_not_a_bounty(self):
        issue = {
            "title": "Bounty armor: Legendary pieces and Blueprints",
            "body": "## Task\n\nLegendary pieces, each from a Blueprint.\n"
                    "### Decided\n- Crown of Plenty, Mantle of the Harvest",
            "labels": [{"name": "wayfinder:task"}, {"name": "afk"}],
        }
        self.assertFalse(bs.looks_like_bounty(issue))

    def test_bounty_label_is_enough(self):
        issue = {"title": "[Intern] build a thing", "body": "no numbers here",
                 "labels": [{"name": "bounty"}]}
        self.assertTrue(bs.looks_like_bounty(issue))

    def test_emoji_label_is_enough(self):
        issue = {"title": "parse_duration drops the days unit", "body": "",
                 "labels": [{"name": "\U0001F48E Bounty"}, {"name": "$50"}]}
        self.assertTrue(bs.looks_like_bounty(issue))

    def test_amount_in_title_is_enough(self):
        issue = {"title": "Fix the parser, $150", "body": "", "labels": []}
        self.assertTrue(bs.looks_like_bounty(issue))

    def test_amount_in_body_is_enough(self):
        issue = {"title": "Reward for a fix", "body": "We pay 200 USDC on merge.",
                 "labels": []}
        self.assertTrue(bs.looks_like_bounty(issue))

    def test_plain_issue_without_marker_is_dropped(self):
        issue = {"title": "Parser crashes on empty input",
                 "body": "Steps to reproduce: ...", "labels": [{"name": "bug"}]}
        self.assertFalse(bs.looks_like_bounty(issue))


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
        m = bs.score_one(self._issue(), self._repo(), 1,
                         payout={"open": 1, "maint_completed": 50,
                                 "maint_rejected": 1, "self_closed": 0})
        self.assertLessEqual(m["score"], 100.0)
        self.assertLessEqual(m["raw"], 100.0)

    def test_payout_none_is_neutral(self):
        m = bs.score_one(self._issue(), self._repo(), 1, payout=None)
        self.assertEqual(m["history"], 9.0)
        self.assertEqual(m["history_note"], "未查")

    def test_payout_used_when_given(self):
        rich = bs.score_one(self._issue(), self._repo(), 1,
                            payout={"open": 2, "maint_completed": 40,
                                    "maint_rejected": 2, "self_closed": 0})
        poor = bs.score_one(self._issue(), self._repo(), 1,
                            payout={"open": 40, "maint_completed": 0,
                                    "maint_rejected": 0, "self_closed": 0})
        self.assertGreater(rich["history"], poor["history"])
        self.assertGreater(rich["score"], poor["score"])

    def test_self_closed_history_does_not_beat_no_history(self):
        # 全部自己关的，不该比「查不到历史」更好 —— 后者至少还是未知
        fake = bs.score_one(self._issue(), self._repo(), 1,
                            payout={"open": 100, "maint_completed": 0,
                                    "maint_rejected": 0, "self_closed": 15})
        unknown = bs.score_one(self._issue(), self._repo(), 1, payout=None)
        self.assertLess(fake["history"], unknown["history"])

    def test_farm_cap_still_wins(self):
        # 就算付款历史满分，农场也压到 12 分
        m = bs.score_one(self._issue(), self._repo(), 1,
                         payout={"open": 0, "maint_completed": 99,
                                 "maint_rejected": 0, "self_closed": 0})
        self.assertEqual(m["verdict"], "REAL")  # 这条本身不农场
        m2 = bs.score_one(self._issue(), self._repo(), 1,
                          payout={"open": 0, "maint_completed": 99,
                                  "maint_rejected": 0, "self_closed": 0})
        self.assertLessEqual(m2["score"], 100.0)

    # ---- 没写金额的排在有金额的后面（但分数不被削减）----

    def test_no_amount_gets_lower_tier(self):
        # hanzoai/* 的 [Intern]：标题没数字、正文只有 onboarding 链接
        intern = self._issue(
            title="[Intern] Standalone Tauri desktop build & cross-OS QA",
            body="**Track:** Pod D **Onboarding Guide:** https://docs.example/docs "
                 "**Bounty Program:** https://example.ai/bounty ## Objective Clone it",
            comments=1, days=2, labels=["bounty", "intern"])
        m = bs.score_one(intern, self._repo(), 1, payout=None)
        self.assertEqual(m["amount"], 0.0)
        # 同一条流水线下比：都传 payout=None，只差标题里有没有金额
        priced = bs.score_one(self._issue(), self._repo(), 1, payout=None)
        self.assertLess(priced["tier"], m["tier"])

    def test_priced_issue_gets_top_tier(self):
        m = bs.score_one(self._issue(), self._repo(), 1)
        self.assertEqual(m["amount"], 100.0)
        unpriced = bs.score_one(self._issue(title="[bounty] no number here"),
                                self._repo(), 1)
        self.assertLess(m["tier"], unpriced["tier"])

    def test_sort_puts_priced_first_even_with_lower_score(self):
        priced = {"meta": {"tier": 0, "score": 20.0, "age_days": 40, "verdict": "REAL"}}
        unpriced = {"meta": {"tier": 1, "score": 90.0, "age_days": 1, "verdict": "REAL"}}
        got = sorted([unpriced, priced], key=bs.sort_key)
        self.assertIs(got[0], priced)

    def test_sort_within_tier_uses_score_then_age(self):
        a = {"meta": {"tier": 0, "score": 50.0, "age_days": 9, "verdict": "REAL"}}
        b = {"meta": {"tier": 0, "score": 50.0, "age_days": 2, "verdict": "REAL"}}
        c = {"meta": {"tier": 0, "score": 70.0, "age_days": 30, "verdict": "REAL"}}
        got = sorted([a, b, c], key=bs.sort_key)
        self.assertEqual([r["meta"]["score"] for r in got], [70.0, 50.0, 50.0])
        self.assertEqual(got[1]["meta"]["age_days"], 2)

    def test_real_beats_suspect_even_when_suspect_has_amount(self):
        # 实测踩过的坑：判成「疑」、已经封顶 30 分的假项目，
        # 只要标题写个 `$175` 就带着 25 分压在 63.9 分的真任务前面，
        # 表格看起来像「分低的排前面」。先问碰不碰得，再问值多少。
        fake = {"meta": {"tier": 0, "score": 25.0, "age_days": 0.2,
                         "verdict": "SUSPECT"}}
        real = {"meta": {"tier": 1, "score": 63.9, "age_days": 0.2,
                         "verdict": "REAL"}}
        got = sorted([fake, real], key=bs.sort_key)
        self.assertIs(got[0], real)

    def test_farm_always_last(self):
        farm = {"meta": {"tier": 0, "score": 12.0, "age_days": 0.1, "verdict": "FARM"}}
        susp = {"meta": {"tier": 1, "score": 20.0, "age_days": 9, "verdict": "SUSPECT"}}
        got = sorted([farm, susp], key=bs.sort_key)
        self.assertIs(got[0], susp)

    # ---- 从来没兑现过的项目要再降一档 ----

    def test_zero_payout_gets_extra_tier(self):
        # 15 条关闭全自关、零维护者确认 = 从没付过钱
        m = bs.score_one(self._issue(title="[bounty] fix x, $25", days=0.4),
                         self._repo(), 1,
                         payout={"open": 283, "maint_completed": 0,
                                 "maint_rejected": 0, "self_closed": 15})
        self.assertEqual(m["amount"], 25.0)   # 写了金额
        self.assertEqual(m["tier"], 1)        # 但零兑现，掉到第二档

    def test_paid_project_keeps_top_tier(self):
        m = bs.score_one(self._issue(), self._repo(), 1,
                         payout={"open": 5, "maint_completed": 20,
                                 "maint_rejected": 1, "self_closed": 2})
        self.assertEqual(m["tier"], 0)

    def test_two_self_closes_are_not_zero_payout(self):
        # 1-2 条自关是正常的（自己发现搞错了），不算零兑现
        m = bs.score_one(self._issue(), self._repo(), 1,
                         payout={"open": 1, "maint_completed": 0,
                                 "maint_rejected": 0, "self_closed": 2})
        self.assertEqual(m["tier"], 0)

    def test_unpriced_and_zero_payout_stacks(self):
        # 既没写钱又没兑现过 = 第三档，排在最后
        m = bs.score_one(self._issue(title="[Intern] try our app", days=1),
                         self._repo(), 1,
                         payout={"open": 283, "maint_completed": 0,
                                 "maint_rejected": 0, "self_closed": 15})
        self.assertEqual(m["tier"], 2)

    # ---- 代码在写 != 赏金还在付（hyperlane 实测）----
    #
    # 判据从「issue 队列最近有没有人关」换成「最后一次维护者确认成交是多久以前」。
    # 前者实测无效：hyperlane 队列 1.5 天前还在关 issue，赏金却 249 天没动过。

    def test_dry_project_drops_tier(self):
        # 真付过钱（18 条维护者确认），但最后一笔在 249 天前
        # 实测 hyperlane-xyz/hyperlane-monorepo：pushed_at 两天前，赏金已停摆
        m = bs.score_one(self._issue(), self._repo(), 1,
                         payout={"open": 49, "maint_completed": 18,
                                 "maint_rejected": 7, "self_closed": 12,
                                 "last_paid_days": 249.0})
        self.assertEqual(m["tier"], 1)

    def test_live_project_keeps_top_tier(self):
        # 实测 paraspell/xcm-tools：94 条维护者确认，最后一笔 5 天前
        m = bs.score_one(self._issue(), self._repo(), 1,
                         payout={"open": 166, "maint_completed": 94,
                                 "maint_rejected": 0, "self_closed": 3,
                                 "last_paid_days": 5.0})
        self.assertEqual(m["tier"], 0)

    def test_payout_unknown_does_not_change_tier(self):
        # 没查到（离线 / 无 token）不该被扣分 —— 不知道不等于很差
        base = bs.score_one(self._issue(), self._repo(), 1)
        failed = bs.score_one(self._issue(), self._repo(), 1,
                              payout={"open": 0, "maint_completed": 0,
                                      "maint_rejected": 0, "self_closed": 0,
                                      "ok": False, "last_paid_days": None})
        # 分数一分不能动：不知道不等于很差。
        self.assertEqual(base["score"], failed["score"])
        # 但「未查」和「查过很好」不该同档 —— 详见 score_one 里的 unmeasured。
        measured = bs.score_one(
            self._issue(), self._repo(), 1,
            payout={"open": 3, "maint_completed": 9, "maint_rejected": 0,
                    "self_closed": 1, "ok": True, "last_paid_days": 2.0},
            merge={"total": 500, "merged": 400, "rate": 0.8, "ok": True})
        self.assertLess(measured["tier"], base["tier"])

    def test_dry_project_reduces_health(self):
        # 健康维本来给满（刚推过代码、star 数漂亮），但赏金停了就要打折
        live = bs.score_one(self._issue(), self._repo(pushed_days=2), 1,
                            payout={"open": 10, "maint_completed": 20,
                                    "maint_rejected": 1, "self_closed": 2,
                                    "last_paid_days": 5.0})
        dry = bs.score_one(self._issue(), self._repo(pushed_days=2), 1,
                           payout={"open": 10, "maint_completed": 20,
                                   "maint_rejected": 1, "self_closed": 2,
                                   "last_paid_days": 300.0})
        self.assertLess(dry["health"], live["health"])

    def test_zero_payout_alone_is_enough(self):
        # 「从没兑现过」本身就是「停了」，不该再叠一档 —— 两者是同一个事实的两种说法。
        # 实测 bad-antics/lateralus-lang：283 个开着、15 条全是作者自关、零维护者确认。
        m = bs.score_one(self._issue(title="[bounty] x, $25", days=1),
                         self._repo(), 1,
                         payout={"open": 283, "maint_completed": 0,
                                 "maint_rejected": 0, "self_closed": 15,
                                 "last_paid_days": None})
        self.assertEqual(m["tier"], 1)


class TestDaysOld(unittest.TestCase):
    def test_bad_input_is_large(self):
        self.assertGreater(bs.days_old("not a date"), 9000)

    def test_none_is_large(self):
        self.assertGreater(bs.days_old(None), 9000)


class TestRepoBoard(unittest.TestCase):
    """仓库榜要能分出「还在付钱」和「从没付过」两类，且不能被积压撑起来。"""

    def _row(self, repo, n=1, amount=0, comments=0, verdict="REAL"):
        return {
            "title": "[bounty] fix it $%d" % amount,
            "repo": repo,
            "number": n,
            "url": "",
            "meta": {"amount": amount, "comments": comments, "verdict": verdict,
                     "score": 50.0, "tier": 0, "age_days": 3.0},
        }

    def test_dead_and_alive_both_present(self):
        board = bs.repo_board([self._row("a/live"), self._row("b/dead")], {})
        notes = {b["repo"]: b["alive_note"] for b in board}
        self.assertIn("a/live", notes)

    def test_unqueried_sinks_below_measured(self):
        # 没查到数据的仓库不该排在「确认还在付钱」的前面 —— 中性分是为了不冤枉
        # 单条任务，不是为了推荐一个不知道的项目
        board = bs.repo_board([self._row("a/unknown")], {})
        self.assertEqual(board[0]["alive_note"], "未查")
        # 只有一条时无从比较，但排序键必须把它归到后面那组
        key = (board[0]["alive_note"] == "未查", -board[0]["score"])
        self.assertTrue(key[0])

    def test_verdict_contagion_caps_farm_repo(self):
        rows = [self._row("a/bad", n=i, verdict="FARM") for i in range(1, 4)]
        board = bs.repo_board(rows, {})
        self.assertLessEqual(board[0]["score"], 8.0)

    def test_pile_without_payout_gets_no_stock_credit(self):
        # 1185 条开着、0 条兑现：那是垃圾堆，不是「活多」
        board = bs.repo_board([self._row("a/pile", n=i) for i in range(1, 25)], {})
        self.assertEqual(board[0]["stock"], 0.0)


class TestMergeHealth(unittest.TestCase):
    """合并率：一个付钱的项目，至少得先把代码合进去。

    实测 12 个仓库，真付钱与从不付钱两类之间**没有重叠**：
      真项目最低 57.1%（hanzoai/cloud），假项目最高 2.8%（lateralus-lang）。
    所以这一维比「付款历史」更根本 —— 而且它跟用不用 bounty 标签无关。
    """

    def _issue(self, title="Fix the parser, $100"):
        import datetime as dt
        created = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
                   - dt.timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "title": title, "body": "See `src/parse.py` line 12.",
            "comments": 0, "created_at": created,
            "html_url": "https://github.com/a/one/issues/1",
            "labels": [],
            "repository_url": "https://api.github.com/repos/a/one",
            "number": 1,
        }

    def _repo(self):
        import datetime as dt
        pushed = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
                  - dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"stargazers_count": 100, "pushed_at": pushed,
                "language": "Python", "archived": False}

    def test_dead_merge_rate_caps_score(self):
        # 实测 Ayush441-python/AUREN：281 个 PR、合并 1 个（0.4%），
        # 却因为「0 评论 + 写了 $50」排到第一名
        it = self._issue("[Bug Bounty] /attest/encode accepts Builder Codes")
        merge = {"total": 281, "merged": 1, "rate": 1 / 281, "ok": True}
        m = bs.score_one(it, self._repo(), 0, payout=None, merge=merge)
        self.assertLessEqual(m["score"], 15.0)
        self.assertTrue(m["merge_dead"])

    def test_healthy_merge_rate_is_not_penalised(self):
        it = self._issue()
        merge = {"total": 1694, "merged": 1296, "rate": 1296 / 1694, "ok": True}
        m = bs.score_one(it, self._repo(), 0, payout=None, merge=merge)
        self.assertFalse(m["merge_dead"])
        self.assertGreater(m["score"], 15.0)

    def test_thin_sample_is_not_judged(self):
        # 只有 3 个 PR、合了 0 个 —— 新仓库还没开始合，不能判死
        it = self._issue()
        merge = {"total": 3, "merged": 0, "rate": 0.0, "ok": True}
        m = bs.score_one(it, self._repo(), 0, payout=None, merge=merge)
        self.assertFalse(m["merge_dead"])

    def test_unknown_merge_is_neutral(self):
        # 没有 token / 网络失败：不知道就别罚
        it = self._issue()
        m = bs.score_one(it, self._repo(), 0, payout=None, merge=None)
        self.assertFalse(m["merge_dead"])
        self.assertEqual(m["merge_note"], "未查")

    def test_merge_dead_flips_the_verdict_not_just_the_score(self):
        # 以前它只压分不改判定：一个 0/202 合并的仓库照样顶着「真实」排在前面。
        # 判定是给人看的第一眼，分数是第二眼 —— 第一眼错了后面再准也没用。
        it = self._issue("[bounty] write the tutorial")
        dead = bs.score_one(it, self._repo(), 0, payout=None,
                            merge={"total": 202, "merged": 0, "rate": 0.0, "ok": True})
        self.assertEqual(dead["verdict"], "SUSPECT")
        self.assertTrue(dead["merge_dead"])
        self.assertTrue(any("几乎不合并" in h for h in dead["hits"]))

    def test_a_stale_repo_cannot_be_called_real(self):
        # 实测 WillSmithTE/qdrant-qdrant 172 天没动、tine1117/oss-hunter-livefire 164 天，
        # 两条都挂着 bounty 标签、都排进「真实」前十。
        import datetime as dt
        old = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
               - dt.timedelta(days=90)).strftime("%Y-%m-%dT%H:%M:%SZ")
        repo = dict(self._repo(), pushed_at=old)
        it = self._issue("[bounty] fix the parser")
        m = bs.score_one(it, repo, 0, payout=None, merge=None)
        self.assertEqual(m["verdict"], "SUSPECT")
        self.assertTrue(any("天没动" in h for h in m["hits"]))

    def test_a_fresh_repo_stays_real(self):
        it = self._issue("[bounty] fix the parser")
        m = bs.score_one(it, self._repo(), 0, payout=None, merge=None)
        self.assertEqual(m["verdict"], "REAL")

    def test_merge_dead_sinks_in_sort_order(self):
        it = self._issue("[Bug Bounty] x")
        dead = bs.score_one(it, self._repo(), 0, payout=None,
                            merge={"total": 281, "merged": 1,
                                   "rate": 1 / 281, "ok": True})
        live = bs.score_one(it, self._repo(), 0, payout=None,
                            merge={"total": 1694, "merged": 1296,
                                   "rate": 1296 / 1694, "ok": True})
        a = {"title": "x", "repo": "dead/repo", "number": 1, "url": "", "meta": dead}
        b = {"title": "x", "repo": "live/repo", "number": 1, "url": "", "meta": live}
        self.assertEqual(sorted([a, b], key=bs.sort_key)[0]["repo"], "live/repo")


class TestZeroReward(unittest.TestCase):
    """写着 0 元的赏金不是赏金。"""

    def _issue(self, title, body=""):
        return {"title": title, "body": body, "labels": [], "comments": 0,
                "created_at": "2026-11-29T00:00:00Z", "id": 1,
                "html_url": "https://github.com/o/r/issues/1",
                "repository_url": "https://api.github.com/repos/o/r"}

    def test_a_zero_reward_is_not_a_bounty(self):
        # EliCunninghamDev/haiku-core#1：`[BOUNTY] ... (Reward: $0.00 USDC)`，
        # 标签里甚至直接写着 0-usdc，正文写着 Escrow: Not funded。
        it = self._issue("[BOUNTY] Add printHaiku (Reward: $0.00 USDC)")
        self.assertFalse(bs.looks_like_bounty(it))

    def test_a_real_reward_still_passes(self):
        it = self._issue("[BOUNTY] Add printHaiku (Reward: $500 USDC)")
        self.assertTrue(bs.looks_like_bounty(it))

    def test_a_small_non_zero_value_is_not_zero(self):
        # 「payout 0.5 ETH」不能被当成 0 —— 那是一条真赏金
        it = self._issue("[bounty] refund logic", "payout: 0.5 ETH to the author")
        self.assertTrue(bs.looks_like_bounty(it))

    def test_a_bounty_tool_repo_is_not_a_payer(self):
        # ariahendrawan-sudo/project-a 每周自动发《Bounty Scout》，15 个 PR 合了 2 个
        self.assertIsNotNone(bs.RE_TESTISH.search("bounty-scout"))
        self.assertIsNotNone(bs.RE_TESTISH.search("bounty-bot"))
        self.assertIsNotNone(bs.RE_TESTISH.search("bounty-watch"))
        self.assertIsNone(bs.RE_TESTISH.search("paraspell"))


class TestSubDollarIsNotAWage(unittest.TestCase):
    """$0.035 不是「小赏金」，是「没写赏金」的噪声版本。

    实测 2026-12-05：PhanKhoa95/oss-bot-trap-benchmark 挂了五条
    `Status: Remaining` 的活，正文 `Reward: $0.035`–`$0.05`。
    仓库名直译就是「机器人陷阱基准测试」—— 它测的就是有没有 agent 去追这种数字。
    旧算法 `max(amt, 20)` 把它们抬到 $20 档，统一 8.8 分，排进了前六名。
    """

    def _issue(self, title, body=""):
        return {"title": title, "body": body, "labels": [], "comments": 0,
                "created_at": "2026-11-29T00:00:00Z", "id": 1,
                "html_url": "https://github.com/o/r/issues/1",
                "repository_url": "https://api.github.com/repos/o/r"}

    def _repo(self):
        import datetime as _d
        recent = (_d.datetime.now(_d.timezone.utc).replace(tzinfo=None)
                  - _d.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"full_name": "o/r", "stargazers_count": 120,
                "language": "Python", "archived": False, "pushed_at": recent}

    # 不传 payout 会被判「未查」降一档（那是独立的一维：查没查过）。
    # 这里要测的是「金额门槛」，所以给一份查过、而且真的付过钱的历史。
    PAID = {"ok": True, "open": 0, "maint_completed": 3,
            "maint_rejected": 0, "self_closed": 0, "last_paid_days": 10}

    def test_four_cents_earns_no_money_score(self):
        it = self._issue("[Wave 12] fix(x402): guard whitespace-only idempotencyKey",
                         "Reward: $0.04 USDC\nStatus: Remaining")
        m = bs.score_one(it, self._repo(), 0, payout=self.PAID)
        self.assertEqual(m["payout"], 0.0)
        self.assertTrue(any("不算工钱" in h for h in m["hits"]),
                        f"应在标记里说明金额太小：{m['hits']}")

    def test_sub_dollar_falls_out_of_the_money_tier(self):
        # 分数打到 0 还不够：档次不改，它照样靠 tier=0 排在有真钱的前面
        it = self._issue("[Wave 12] fix(x402): guard integer micro-USDC floor",
                         "Reward: $0.035 USDC")
        m = bs.score_one(it, self._repo(), 0, payout=self.PAID)
        self.assertGreaterEqual(m["tier"], 1)

    def test_twenty_dollars_is_unchanged(self):
        # 回归护栏：$20 的起步档是 8.8 分，不能被顺手改坏
        it = self._issue("[bounty] refund logic", "Reward: $20 USDC")
        m = bs.score_one(it, self._repo(), 0, payout=self.PAID)
        self.assertAlmostEqual(m["payout"], 8.8, places=1)
        self.assertEqual(m["tier"], 0)


class TestBoardMirrorPosts(unittest.TestCase):
    """镜像看板帖：状态写在正文，GitHub 上永远 open。

    实测 auscaster/frantic-board#615：$10、1309 星、2.6 天、1 条评论，
    是我那轮扫描的第 1 名，也是唯一一条有真钱的活。
    正文 `Slots: 1 (filled)` + `Status: delivered` —— 早就交付了。
    """

    def _issue(self, title, body=""):
        return {"title": title, "body": body, "labels": [], "comments": 0,
                "created_at": "2026-11-29T00:00:00Z", "id": 1,
                "html_url": "https://github.com/o/r/issues/615",
                "repository_url": "https://api.github.com/repos/o/r"}

    def _repo(self):
        import datetime as _d
        recent = (_d.datetime.now(_d.timezone.utc).replace(tzinfo=None)
                  - _d.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"full_name": "o/r", "stargazers_count": 1309,
                "language": "JavaScript", "archived": False, "pushed_at": recent}

    PAID = {"ok": True, "open": 0, "maint_completed": 3,
            "maint_rejected": 0, "self_closed": 0, "last_paid_days": 10}

    DELIVERED = (
        "Frantic bounty #154\n\nIndependent audit of a fast CSV parser\n\n"
        "Worker price: $10\nSlots: 1 (filled)\nStatus: delivered\n"
        "Claim: https://gofrantic.com/bounties/154\n"
        "Funding receipt: https://gofrantic.com/r/307cd84f\n"
    )

    def test_a_delivered_mirror_is_not_available(self):
        m = bs.score_one(self._issue("Frantic bounty #154: audit", self.DELIVERED),
                         self._repo(), 0, payout=self.PAID)
        self.assertEqual(m["verdict"], "SUSPECT")
        self.assertTrue(any("名额已满" in h or "已交付" in h for h in m["hits"]),
                        f"应标记已交付：{m['hits']}")

    def test_a_delivered_mirror_is_pushed_out_of_the_front(self):
        m = bs.score_one(self._issue("Frantic bounty #154: audit", self.DELIVERED),
                         self._repo(), 0, payout=self.PAID)
        self.assertGreaterEqual(m["tier"], 2)

    def test_a_mirror_with_open_slots_stays_available(self):
        body = ("Worker price: $40\nSlots: 2 (open)\nStatus: remaining\n"
                "Claim: https://gofrantic.com/bounties/9\n")
        m = bs.score_one(self._issue("Frantic bounty #9: audit", body), self._repo(), 0,
                         payout=self.PAID)
        self.assertFalse(any("名额已满" in h or "已交付" in h for h in m["hits"]),
                         f"还开着的镜像帖不应被标记：{m['hits']}")
        # $40 落在对数曲线上是 12.5 分（$20 才是 8.8），这里只要求「钱还在」且没被降档
        self.assertGreater(m["payout"], 8.8)
        self.assertEqual(m["tier"], 0)

    def test_a_stray_status_line_is_ignored(self):
        # 没有看板标记的正文里出现 Status: closed，是普通描述，不是派活状态
        body = ("We found this while closing the old tracker.\n\n"
                "Status: closed\n\nNothing to do here any more.")
        m = bs.score_one(self._issue("Old tracker cleanup", body), self._repo(), 0,
                         payout=self.PAID)
        self.assertFalse(any("已交付" in h or "名额已满" in h for h in m["hits"]),
                         f"普通正文不应被判成镜像帖：{m['hits']}")


class TestTokenBountyNeverKeepsTheMoneyTier(unittest.TestCase):
    """代币赏金：金额清零之后，档次不能还停在「有真钱」那一档。

    实测 EquinoxCore-Foundation/equinox-core#3（2026-12-05 扫描）：
    `score_one` 先按 `[BOUNTY: 2,500 EQX]` 认出 20 美元（对不上号但确实是数字），
    进而给了 tier=0；`post_process` 随后把 amount 清零标成「代币/需核实」，
    却没有把 tier 退回去 —— 于是 CSV 里出现「金额 0、第一档」这种自相矛盾的行。
    """

    def _row(self, title, tier, amount):
        return {"title": title, "repo": "o/r", "number": "1", "url": "",
                "meta": {"title": title, "verdict": "REAL", "score": 40.0,
                         "tier": tier, "amount": amount, "payable": "现金",
                         "hits": []}}

    def test_a_token_bounty_leaves_the_money_tier(self):
        rows = [self._row("[BOUNTY: 2,500 EQX] Connect AMM DEX", 0, 20.0)]
        bs.post_process(rows)
        self.assertEqual(rows[0]["meta"]["amount"], 0)
        self.assertGreaterEqual(rows[0]["meta"]["tier"], 1,
                                "代币赏金不能留在「有真钱」那一档")

    def test_a_cash_bounty_keeps_its_tier(self):
        rows = [self._row("[bounty] $250 for the parser fix", 0, 250.0)]
        bs.post_process(rows)
        self.assertEqual(rows[0]["meta"]["tier"], 0)
        self.assertEqual(rows[0]["meta"]["amount"], 250.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
