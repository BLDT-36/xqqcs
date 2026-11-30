#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线复原与离线仓库榜的单元测试。只用标准库，不联网。"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bounty_scout as bs


class TestPayFromNote(unittest.TestCase):
    """离线看 CSV 时，付款历史要从那两列人话里复原出来。"""

    def test_maintainer_count_is_read(self):
        h = bs.pay_from_note("94/100 维护者确认", "最后一次 5 天前")
        self.assertEqual(h["maint_completed"], 94)
        self.assertEqual(h["last_paid_days"], 5.0)

    def test_full_sample_is_not_flagged_capped(self):
        # 分母 9 说明当时看全了；分母 100 才是采样撞到上限
        self.assertFalse(bs.pay_from_note("9/9 维护者确认", "最后一次 17 天前")["capped"])
        self.assertTrue(bs.pay_from_note("94/100 维护者确认", "最后一次 5 天前")["capped"])

    def test_self_closed_is_read(self):
        h = bs.pay_from_note("1 条自关", "从没付过")
        self.assertEqual(h["maint_completed"], 0)
        self.assertEqual(h["self_closed"], 1)

    def test_no_record_is_known_zero_not_unknown(self):
        # 「无成交记录」是查过了没成交，跟「未查」不是一回事
        h = bs.pay_from_note("无成交记录", "从没付过")
        self.assertIsNotNone(h)
        self.assertEqual(h["maint_completed"], 0)
        self.assertIsNone(h["last_paid_days"])

    def test_unqueried_is_none(self):
        self.assertIsNone(bs.pay_from_note("未查", "未查"))
        self.assertIsNone(bs.pay_from_note("", ""))

    def test_last_paid_comes_from_the_activity_column(self):
        self.assertEqual(
            bs.pay_from_note("25/100 维护者确认", "最后一次 20 天前")["last_paid_days"], 20.0)
        self.assertIsNone(
            bs.pay_from_note("25/100 维护者确认", "从没付过")["last_paid_days"])


class TestBoardOffline(unittest.TestCase):
    """离线仓库榜：数据从 CSV 复原，且空仓库不能靠「没人评论」拿分。"""

    def _row(self, repo, n=1, comments=0, hist_note="", act_note="", verdict="REAL"):
        return {
            "title": "[bounty] fix it",
            "repo": repo,
            "number": n,
            "url": "",
            "meta": {"amount": 0, "comments": comments, "verdict": verdict,
                     "score": 50.0, "tier": 1, "age_days": 3.0,
                     "history_note": hist_note, "activity_note": act_note},
        }

    def test_offline_reads_the_payment_history(self):
        rows = [self._row("a/paid", hist_note="94/100 维护者确认",
                          act_note="最后一次 5 天前")]
        b = bs.repo_board(rows, {}, offline=True)[0]
        self.assertEqual(b["maint"], 94)
        self.assertEqual(b["alive_note"], "最后 5 天前")
        self.assertTrue(b["offline"])

    def test_offline_marks_unknown_when_the_csv_says_so(self):
        b = bs.repo_board([self._row("a/unknown", hist_note="未查", act_note="未查")],
                          {}, offline=True)[0]
        self.assertEqual(b["alive_note"], "未查")

    def test_empty_house_gets_no_competition_credit(self):
        # 从没付过 + 0 评论：那不是清静，是坟场。实测 relayhop/sn-monetization-runtime
        # 靠这一项拿了 22 分，压在真付过钱的仓库上面。
        rows = [self._row("a/empty", n=i, comments=0,
                          hist_note="无成交记录", act_note="从没付过")
                for i in range(1, 6)]
        b = bs.repo_board(rows, {}, offline=True)[0]
        self.assertEqual(b["crowd"], 0.0)
        self.assertLess(b["score"], 15.0)

    def test_a_real_payer_keeps_its_competition_credit(self):
        # 付过钱的项目 0 评论 = 真没人抢，这分要留着
        rows = [self._row("a/paid", hist_note="9/9 维护者确认",
                          act_note="最后一次 2 天前")]
        b = bs.repo_board(rows, {}, offline=True)[0]
        self.assertEqual(b["crowd"], 15.0)


if __name__ == "__main__":
    unittest.main()
