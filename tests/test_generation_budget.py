"""Offline budget checks. The mock transport records only synthetic payloads."""
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from generation.budget import BudgetError, EXHAUSTED, GenerationBudget, NO_PRICE, UNKNOWN, allowance, tariff


class GenerationBudgetTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "example.sqlite3"
        self.settings = dict(ZZZ_BASE_URL="https://api.deepseek.com", ZZZ_MODEL="deepseek-flash",
                             ZZZ_STRONG_MODEL="deepseek-v4-pro")
        self.url, self.rates = tariff(self.settings)
        self.calls = []

    def dispatch(self, ledger, response, *, review=False, url=None):
        def transport(endpoint, key, body, timeout):
            self.assertEqual(body["stream_options"], {"include_usage": True})
            self.calls.append(body["model"])
            if isinstance(response, Exception):
                raise response
            return response
        payload = dict(model="deepseek-v4-pro" if review else "deepseek-flash",
                       stream=True, max_tokens=100, messages=[dict(role="user", content="练习")])
        return ledger.wrap(transport)(url or self.url, "unused", payload, 5)

    def test_all_items_and_stages_share_one_allowance_and_cannot_reset_it(self):
        ledger = GenerationBudget.create(self.path, "0.008", (self.url, self.rates))
        usage = {"usage": {"prompt_tokens": 100, "completion_tokens": 50}}
        self.dispatch(ledger, usage)
        self.assertEqual(ledger.state(), (Decimal("0.000600"), None))
        # New process, second stage. The review's conservative reservation now
        # exceeds the balance, even though the draft fit.
        with self.assertRaisesRegex(BudgetError, EXHAUSTED):
            self.dispatch(GenerationBudget(self.path), usage, review=True)
        with self.assertRaisesRegex(BudgetError, EXHAUSTED):
            self.dispatch(ledger, usage)
        self.assertEqual(self.calls, ["deepseek-flash"])
        self.assertEqual(ledger.state(), (Decimal("0.000600"), EXHAUSTED))
        with self.assertRaises(FileExistsError):
            GenerationBudget.create(self.path, 8, (self.url, self.rates))

    def test_failed_content_is_charged_and_unknown_usage_cannot_restart(self):
        for index, invalid in enumerate([{}, TimeoutError(), {"usage":{"prompt_tokens":2}},
                                        {"usage":{"prompt_tokens":20,"completion_tokens":101}}]):
            with self.subTest(index=index):
                path = self.path.with_name(str(index) + ".sqlite3")
                ledger = GenerationBudget.create(path, 1, (self.url, self.rates))
                self.dispatch(ledger, {"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 10}},
                              review=True)
                self.assertEqual(ledger.state()[0], Decimal("0.000450"))
                with self.assertRaisesRegex(BudgetError, UNKNOWN):
                    self.dispatch(ledger, invalid)
                reserved, reason = ledger.state()
                self.assertEqual(reason, UNKNOWN)
                self.assertGreater(reserved, Decimal("0.000450"))
                self.assertLessEqual(reserved, 1)
                with self.assertRaisesRegex(BudgetError, UNKNOWN):
                    self.dispatch(GenerationBudget(path), {})
                self.assertEqual(len(self.calls), (index + 1) * 2)

    def test_unpriced_provider_or_model_and_bad_approval_are_refused(self):
        invalid = [dict(ZZZ_BASE_URL="https://offline.invalid"), dict(ZZZ_STRONG_MODEL="unknown"),
                   dict(ZZZ_GENERATION_CNY_PER_MILLION='{"deepseek-flash":[0,1]}')]
        for patch in invalid:
            with self.assertRaisesRegex(BudgetError, NO_PRICE):
                tariff(self.settings | patch)
        for amount in ["NaN", "-1", 0, "0.0000001", "Infinity"]:
            with self.assertRaisesRegex(BudgetError, "INVALID_GENERATION_BUDGET"):
                allowance(amount)

    def test_custom_rates_round_up_and_changed_endpoint_is_not_allowed(self):
        settings = self.settings | dict(ZZZ_BASE_URL="https://offline.invalid",
            ZZZ_GENERATION_CNY_PER_MILLION='{"deepseek-flash":[0.2,0.3],"deepseek-v4-pro":[1,4]}')
        pricing = tariff(settings)
        ledger = GenerationBudget.create(self.path, "0.000200", pricing)
        self.dispatch(ledger, {"usage":{"prompt_tokens":1,"completion_tokens":2}}, url=pricing[0])
        self.assertEqual(ledger.state(), (Decimal("0.000001"), None))
        with self.assertRaisesRegex(BudgetError, NO_PRICE):
            self.dispatch(ledger, {})
        self.assertEqual(len(self.calls), 1)

    def test_crash_between_reservation_and_settlement_cannot_double_dispatch(self):
        ledger = GenerationBudget.create(self.path, "8", (self.url, self.rates))
        ledger._reserve(self.url, dict(model="deepseek-flash", max_tokens=100,
                                       messages=[dict(role="user", content="隔离测试")]))
        with self.assertRaisesRegex(BudgetError, UNKNOWN):
            self.dispatch(GenerationBudget(self.path), {})
        self.assertEqual(self.calls, [])
