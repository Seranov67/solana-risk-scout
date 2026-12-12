import unittest
import io
import json
from unittest.mock import patch
from contextlib import redirect_stdout
import scout
from scout import market_observation, chain_observation, changes, number, valid_mint, signals, baseline_eligible
from decimal import Decimal

MINT = "So11111111111111111111111111111111111111112"

class ScoutTests(unittest.TestCase):
    def test_exact_mint_only_and_zero(self):
        pool = {"attributes": {"address": "pool", "reserve_in_usd": "0", "volume_usd": {"h24": "10"}}, "relationships": {"base_token": {"data": {"id": "solana_" + MINT}}}}
        self.assertEqual(market_observation({"data": [pool]}, MINT)["liquidity_usd"], "0")
        self.assertEqual(market_observation({"data": [pool]}, "A" * 32)["status"], "unknown")

    def test_missing_market_and_invalid_values(self):
        self.assertEqual(market_observation({}, MINT)["status"], "unknown")
        self.assertIsNone(number("NaN"))
        self.assertIsNone(number(None))

    def test_missing_and_parsed_chain(self):
        self.assertEqual(chain_observation({"result": {"value": None, "context": {"slot": 2}}})["status"], "unknown")
        data = {"result": {"context": {"slot": 3}, "value": {"owner": "program", "data": {"parsed": {"type": "mint", "info": {"mintAuthority": None, "freezeAuthority": "key", "supply": "0", "decimals": 9}}}}}}
        got = chain_observation(data)
        self.assertFalse(got["mint_authority_present"])
        self.assertTrue(got["freeze_authority_present"])
        self.assertEqual(got["supply_raw"], "0")
        del data["result"]["value"]["data"]["parsed"]["info"]["mintAuthority"]
        self.assertEqual(chain_observation(data)["status"], "unknown")

    def test_invalid_schema_and_mint(self):
        self.assertEqual(market_observation({"data": [{"relationships": "invalid"}]}, MINT)["status"], "unknown")
        self.assertFalse(valid_mint("z" * 44))
        self.assertTrue(valid_mint(MINT))
        self.assertEqual(changes({}, [1])["status"], "unknown")
        x = {"mint": MINT, "market": {"liquidity_usd": "5"}}
        self.assertEqual(changes(x, x)["status"], "unknown")
        x["market"]["pool_address"] = "p"
        self.assertEqual(changes(x, {"mint": MINT, "market": {"pool_address": "p", "liquidity_usd": "bad"}})["status"], "unknown")

    def test_invalid_baseline_numeric_extremes(self):
        x = {"mint": MINT, "market": {"pool_address": "p", "liquidity_usd": "5"}}
        self.assertEqual(changes(x, {"mint": MINT, "market": None})["status"], "unknown")
        old = {"mint": MINT, "market": {"pool_address": "p", "liquidity_usd": "1e-999999999"}}
        self.assertEqual(changes(x, old)["status"], "unknown")

    def test_alert_and_partial_data(self):
        report = {"change": {"status": "observed", "liquidity_change_pct": "-20", "liquidity_change_pct_exact": "-20"}, "market": {"status": "observed"}, "chain": {"status": "unknown", "reason": "HTTP 429"}}
        got = signals(report, Decimal(20))
        self.assertEqual([x["type"] for x in got], ["liquidity_drop", "data_unavailable"])
        report["change"]["status"] = "unknown"
        self.assertEqual([x["type"] for x in signals(report, Decimal(20))], ["data_unavailable"])

    def test_threshold_precision_and_baseline_retention(self):
        old = {"mint": MINT, "market": {"status": "observed", "pool_address": "p", "liquidity_usd": "100"}}
        incomplete = {"mint": MINT, "market": {"status": "observed", "pool_address": "p", "liquidity_usd": None}}
        self.assertFalse(baseline_eligible(incomplete))
        self.assertTrue(baseline_eligible(old))
        current = {"mint": MINT, "market": {"status": "observed", "pool_address": "p", "liquidity_usd": "80.004"}, "chain": {"status": "observed"}}
        current["change"] = changes(current, old)
        self.assertEqual(signals(current, Decimal(20)), [])
        current["market"]["liquidity_usd"] = "50"
        current["change"] = changes(current, old)
        self.assertEqual(signals(current, Decimal(20))[0]["type"], "liquidity_drop")

    def test_watch_keeps_last_good_baseline(self):
        def report(liq):
            return {"mint": MINT, "market": {"status": "observed", "pool_address": "pool", "liquidity_usd": liq}, "chain": {"status": "observed"}}
        stream = io.StringIO()
        with patch.object(scout, "collect", side_effect=[report("100"), report(None), report("50")]), patch.object(scout.time, "sleep"), patch.object(scout.sys, "argv", ["scout.py", MINT, "--watch", "60", "--count", "3"]), redirect_stdout(stream):
            self.assertEqual(scout.main(), 0)
        text = stream.getvalue()
        self.assertIn('"liquidity_change_pct_exact": "-50.0"', text)
        self.assertIn('"type": "liquidity_drop"', text)

    def test_negative_liquidity_unknown(self):
        pool = {"attributes": {"address": "pool", "reserve_in_usd": "-1"}, "relationships": {"base_token": {"data": {"id": "solana_" + MINT}}}}
        self.assertEqual(market_observation({"data": [pool]}, MINT)["status"], "unknown")
        x = {"mint": MINT, "market": {"pool_address": "p", "liquidity_usd": "-1"}}
        old = {"mint": MINT, "market": {"pool_address": "p", "liquidity_usd": "100"}}
        self.assertEqual(changes(x, old)["status"], "unknown")

    def test_zero_drop_is_not_repeated(self):
        def report(liq):
            return {"mint": MINT, "market": {"status": "observed", "pool_address": "pool", "liquidity_usd": liq}, "chain": {"status": "observed"}}
        stream = io.StringIO()
        with patch.object(scout, "collect", side_effect=[report("100"), report("0"), report("0")]), patch.object(scout.time, "sleep"), patch.object(scout.sys, "argv", ["scout.py", MINT, "--watch", "60", "--count", "3"]), redirect_stdout(stream):
            scout.main()
        self.assertEqual(stream.getvalue().count('"type": "liquidity_drop"'), 1)

    def test_baseline(self):
        now = {"mint": MINT, "market": {"pool_address": "p", "liquidity_usd": "120"}}
        old = {"mint": MINT, "market": {"pool_address": "p", "liquidity_usd": "100"}}
        self.assertEqual(changes(now, old)["liquidity_change_pct"], "20.00")
        old["market"]["pool_address"] = "other"
        self.assertEqual(changes(now, old)["status"], "unknown")
        self.assertEqual(changes(now, None)["status"], "unknown")

if __name__ == "__main__":
    unittest.main()
