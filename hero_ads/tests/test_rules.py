import json
import unittest
from pathlib import Path

from hero_ads.naver import sign
from hero_ads.rules import AdStat, budget_status, daily_budget_krw, evaluate

CFG = json.loads((Path(__file__).parent.parent / "config.json").read_text(encoding="utf-8"))


def act(stat):
    return evaluate([stat], CFG)[0].action


class RulesTest(unittest.TestCase):
    def test_zero_conversion_with_spend_is_paused(self):
        self.assertEqual(act(AdStat("naver", "k1", "익산데이트", "keyword",
                                    impressions=500, clicks=20, spend_krw=12000)), "pause")

    def test_high_cpa_is_paused(self):
        self.assertEqual(act(AdStat("naver", "k1", "x", "keyword", impressions=500,
                                    clicks=30, spend_krw=24000, conversions=2)), "pause")

    def test_low_ctr_is_paused(self):
        self.assertEqual(act(AdStat("naver", "k1", "x", "keyword", impressions=5000,
                                    clicks=10, spend_krw=3000, conversions=1)), "pause")

    def test_cheap_conversions_are_winner(self):
        self.assertEqual(act(AdStat("naver", "k1", "x", "keyword", impressions=800,
                                    clicks=40, spend_krw=6000, conversions=3)), "winner")

    def test_small_spend_is_kept(self):
        self.assertEqual(act(AdStat("naver", "k1", "x", "keyword",
                                    impressions=100, clicks=3, spend_krw=900)), "keep")

    def test_untracked_channel_not_paused_for_zero_conversions(self):
        s = AdStat("meta", "a1", "x", "ad", impressions=900, clicks=12, spend_krw=3000,
                   conv_tracked=False)
        self.assertEqual(act(s), "keep")

    def test_untracked_channel_paused_for_expensive_clicks(self):
        s = AdStat("meta", "a1", "x", "ad", impressions=900, clicks=10, spend_krw=8000,
                   conv_tracked=False)
        self.assertEqual(act(s), "pause")

    def test_protected_and_inactive(self):
        cfg = json.loads(json.dumps(CFG)); cfg["rules"]["protected_ids"] = ["k9"]
        s = AdStat("naver", "k9", "x", "keyword", spend_krw=99999)
        self.assertEqual(evaluate([s], cfg)[0].action, "keep")
        self.assertEqual(evaluate([AdStat("naver", "k2", "x", "keyword", spend_krw=99999,
                                          active=False)], CFG), [])

    def test_budget_status(self):
        self.assertEqual(budget_status(100000, CFG), "ok")
        self.assertEqual(budget_status(191000, CFG), "freeze_new")
        self.assertEqual(budget_status(200000, CFG), "stop_all")

    def test_daily_budget_within_cap(self):
        total = sum(daily_budget_krw(c, CFG) for c in ("naver", "meta", "daangn")) * 30
        self.assertLessEqual(total, CFG["budget"]["monthly_cap_krw"])

    def test_naver_signature_known_value(self):
        # HMAC-SHA256("secret", "1700000000000.GET./ncc/campaigns") base64
        import base64, hashlib, hmac
        exp = base64.b64encode(hmac.new(b"secret", b"1700000000000.GET./ncc/campaigns",
                                        hashlib.sha256).digest()).decode()
        self.assertEqual(sign("1700000000000", "GET", "/ncc/campaigns", "secret"), exp)


if __name__ == "__main__":
    unittest.main()
