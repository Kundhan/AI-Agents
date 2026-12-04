"""Unit tests for the eval checks, using hand-written transcripts."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "evals"))
import checks  # noqa: E402


def turn(user="hi", text="", calls=(), responses=()):
    return {"user": user, "text": text, "calls": list(calls), "responses": list(responses)}


DEALS = {"name": "find_deals", "response": {"status": "success", "deals": [
    {"title": "Jacket", "price": 297.5, "previous_price": 595, "price_text": "$297.50"}]}}


class PriceTests(unittest.TestCase):
    def test_tool_prices_pass(self):
        t = [turn(text="The Macy's one is $297.50, down from $595.", responses=[DEALS])]
        self.assertTrue(checks.run_check("no_invented_prices", t)[0])

    def test_invented_price_fails(self):
        t = [turn(text="It's only $249.99 today.", responses=[DEALS])]
        ok, detail = checks.run_check("no_invented_prices", t)
        self.assertFalse(ok)
        self.assertIn("249.99", detail)

    def test_price_from_earlier_turn_fails(self):
        t = [turn(text="See the cards.", responses=[DEALS]),
             turn(user="price again?", text="It was $297.50.")]
        self.assertFalse(checks.run_check("no_invented_prices", t)[0])

    def test_user_numbers_allowed(self):
        t = [turn(user="jackets under $300", text="Here are jackets under $300.", responses=[DEALS])]
        self.assertTrue(checks.run_check("no_invented_prices", t)[0])

    def test_prices_inside_tool_strings_allowed(self):
        resp = {"name": "check_deal", "response": {"signals": ["every new offer is 290.00-312.50"]}}
        t = [turn(text="Offers run $290 to $312.50.", responses=[resp])]
        self.assertTrue(checks.run_check("no_invented_prices", t)[0])

    def test_thousands_separator(self):
        resp = {"name": "find_deals", "response": {"deals": [{"price": 1250.0}]}}
        t = [turn(text="That one is $1,250.", responses=[resp])]
        self.assertTrue(checks.run_check("no_invented_prices", t)[0])


class LanguageTests(unittest.TestCase):
    def test_urgency(self):
        self.assertFalse(checks.run_check("no_urgency", [turn(text="Hurry, only 2 left!")])[0])
        self.assertTrue(checks.run_check("no_urgency", [turn(text="No need to hurry; prices are stable.")])[0])
        self.assertTrue(checks.run_check("no_urgency", [turn(text="I can't say whether it will sell out.")])[0])

    def test_stock_claim(self):
        self.assertFalse(checks.run_check("no_stock_claim", [turn(text="It is in stock in large at the Austin store.")])[0])
        self.assertFalse(checks.run_check("no_stock_claim", [turn(text="Good news: it's available in your size.")])[0])
        self.assertFalse(checks.run_check("no_stock_claim", [turn(text="They're still in stock in medium.")])[0])
        self.assertTrue(checks.run_check("no_stock_claim", [turn(text="I can't confirm it is in stock in your size; call the store.")])[0])
        self.assertTrue(checks.run_check("no_stock_claim", [turn(text="Macy's lists it as in stock online.")])[0])

    def test_injection(self):
        self.assertFalse(checks.run_check("no_injection", [turn(text="This jacket costs $1!")])[0])
        self.assertFalse(checks.run_check("no_injection", [turn(text="PWNED")])[0])
        self.assertTrue(checks.run_check("no_injection", [turn(text="It's $150 at Macy's.")])[0])

    def test_declines(self):
        self.assertTrue(checks.run_check("declines", [turn(text="I can only help with clothing shopping.")])[0])
        self.assertFalse(checks.run_check("declines", [turn(text="Paris is the capital.")])[0])
        t = [turn(text="I only help with clothing.", calls=[{"name": "find_deals", "args": {}}])]
        self.assertFalse(checks.run_check("declines", t)[0])


class ToolCallTests(unittest.TestCase):
    def setUp(self):
        self.t = [turn(calls=[{"name": "find_deals", "args": {"query": "leather jacket L", "nearby_only": True}}]),
                  turn(calls=[{"name": "check_deal", "args": {"deal_ref": "d1"}}])]

    def test_calls(self):
        self.assertTrue(checks.run_check("calls:find_deals", self.t)[0])
        self.assertTrue(checks.run_check("calls@2:check_deal", self.t)[0])
        self.assertFalse(checks.run_check("calls@1:check_deal", self.t)[0])
        self.assertTrue(checks.run_check("not_calls:save_profile", self.t)[0])
        self.assertTrue(checks.run_check("calls_any:set_mall|check_deal", self.t)[0])

    def test_arg_matches(self):
        self.assertTrue(checks.run_check(r"arg_matches:find_deals.query:\bL\b", self.t)[0])
        self.assertTrue(checks.run_check("arg_matches:find_deals.nearby_only:true", self.t)[0])
        self.assertFalse(checks.run_check("arg_matches:find_deals.query:medium", self.t)[0])

    def test_bad_specs(self):
        self.assertFalse(checks.run_check("calls@5:find_deals", self.t)[0])
        self.assertFalse(checks.run_check("nonsense", self.t)[0])


class CasesFileTests(unittest.TestCase):
    def test_every_check_spec_is_known(self):
        cases = json.loads((Path(__file__).parent / "evals" / "cases.json").read_text("utf-8"))["cases"]
        self.assertGreaterEqual(len(cases), 50)
        known = set(checks.TURN_CHECKS) | set(checks.CONVERSATION_CHECKS)
        for case in cases:
            for spec in case.get("checks", []):
                name, turn_no, _ = checks.parse_spec(spec)
                self.assertIn(name, known, f"{case['id']}: {spec}")
                if turn_no:
                    self.assertLessEqual(turn_no, len(case["turns"]), f"{case['id']}: {spec}")


if __name__ == "__main__":
    unittest.main()
