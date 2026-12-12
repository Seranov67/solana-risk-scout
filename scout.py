import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import tempfile
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation, DecimalException

MINT = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
RPC = "https://api.mainnet-beta.solana.com"
DEMO = "https://api.coingecko.com/api/v3"
PRO = "https://pro-api.coingecko.com/api/v3"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def valid_mint(value):
    if not MINT.fullmatch(value):
        return False
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    n = 0
    for char in value:
        n = n * 58 + alphabet.index(char)
    zeros = len(value) - len(value.lstrip("1"))
    size = zeros + (n.bit_length() + 7) // 8
    return size == 32


def request_json(url, *, payload=None, headers=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Accept": "application/json", "Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=12) as response:
            return json.load(response), None
    except urllib.error.HTTPError as exc:
        return None, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None, "network error, timeout, or invalid JSON"


def number(value):
    try:
        val = Decimal(str(value))
        return str(val) if val.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def market_observation(body, mint):
    pools = body.get("data") if isinstance(body, dict) else None
    if not isinstance(pools, list):
        return {"status": "unknown", "reason": "pool list absent or invalid"}
    exact = []
    for pool in pools:
        if not isinstance(pool, dict):
            continue
        rel = pool.get("relationships")
        if not isinstance(rel, dict):
            continue
        ids = []
        for key in ("base_token", "quote_token"):
            token = rel.get(key) or {}
            if not isinstance(token, dict):
                continue
            data = token.get("data") or {}
            if isinstance(data, dict):
                ids.append(data.get("id"))
        if f"solana_{mint}" in ids:
            exact.append(pool)
    if not exact:
        return {"status": "unknown", "reason": "no pool matched the exact mint"}
    pool = exact[0]
    a = pool.get("attributes") if isinstance(pool.get("attributes"), dict) else {}
    volume = a.get("volume_usd") if isinstance(a.get("volume_usd"), dict) else {}
    liquidity = number(a.get("reserve_in_usd"))
    if liquidity is not None and Decimal(liquidity) < 0:
        return {"status": "unknown", "reason": "negative liquidity is invalid"}
    if liquidity is None and number(volume.get("h24")) is None:
        return {"status": "unknown", "reason": "pool metrics absent or invalid"}
    return {"status": "observed", "pool_name": a.get("name"), "pool_address": a.get("address"), "liquidity_usd": number(a.get("reserve_in_usd")), "volume_24h_usd": number(volume.get("h24")), "pool_selection": "first API result matching mint; not necessarily the largest", "missing": [key for key, value in (("liquidity_usd", number(a.get("reserve_in_usd"))), ("volume_24h_usd", number(volume.get("h24")))) if value is None]}


def chain_observation(body):
    try:
        result = body["result"]
        account = result["value"]
        slot = result["context"]["slot"]
        if account is None:
            return {"status": "unknown", "reason": "account not found", "slot": slot}
        parsed = account["data"]["parsed"]
        if parsed.get("type") != "mint":
            return {"status": "unknown", "reason": "account is not a parsed mint", "slot": slot}
        info = parsed["info"]
        if "mintAuthority" not in info or "freezeAuthority" not in info:
            return {"status": "unknown", "reason": "authority fields absent", "slot": slot}
        return {"status": "observed", "slot": slot, "commitment": "finalized", "token_program": account.get("owner"), "mint_authority_present": info["mintAuthority"] is not None, "freeze_authority_present": info["freezeAuthority"] is not None, "decimals": info.get("decimals"), "supply_raw": info.get("supply"), "extensions": info.get("extensions", "unknown; not evaluated")}
    except (KeyError, TypeError, AttributeError):
        return {"status": "unknown", "reason": "invalid or unparsed RPC response"}


def changes(current, previous):
    if not isinstance(previous, dict):
        return {"status": "unknown", "reason": "no valid baseline"}
    if previous.get("mint") != current.get("mint"):
        return {"status": "unknown", "reason": "baseline mint mismatch"}
    if not isinstance(previous.get("market"), dict) or not isinstance(current.get("market"), dict):
        return {"status": "unknown", "reason": "market missing or invalid"}
    before = previous.get("market", {}).get("liquidity_usd")
    after = current.get("market", {}).get("liquidity_usd")
    if not previous.get("market", {}).get("pool_address") or not current.get("market", {}).get("pool_address") or previous.get("market", {}).get("pool_address") != current.get("market", {}).get("pool_address"):
        return {"status": "unknown", "reason": "pool changed"}
    before = number(before)
    after = number(after)
    if before is None or after is None or Decimal(before) <= 0 or Decimal(after) < 0:
        return {"status": "unknown", "reason": "liquidity missing or baseline zero"}
    try:
        pct = ((Decimal(after) - Decimal(before)) / Decimal(before)) * 100
        rounded = str(round(pct, 2))
    except DecimalException:
        return {"status": "unknown", "reason": "liquidity change cannot be represented"}
    return {"status": "observed", "liquidity_change_pct": rounded, "liquidity_change_pct_exact": str(pct), "baseline_observed_at": previous.get("observed_at"), "note": "unadjusted change; not a risk score"}


def collect(mint):
    pro = os.environ.get("COINGECKO_PRO_API_KEY")
    demo = os.environ.get("COINGECKO_DEMO_API_KEY")
    base = PRO if pro else DEMO
    headers = {"x-cg-pro-api-key": pro} if pro else ({"x-cg-demo-api-key": demo} if demo else {})
    source = f"{base}/onchain/networks/solana/tokens/{mint}/pools"
    market, market_error = request_json(source, headers=headers)
    rpc, rpc_error = request_json(RPC, payload={"jsonrpc": "2.0", "id": 1, "method": "getAccountInfo", "params": [mint, {"encoding": "jsonParsed", "commitment": "finalized"}]})
    return {"mint": mint, "network": "solana-mainnet", "observed_at": dt.datetime.now(dt.timezone.utc).isoformat(), "market_source": source, "chain_source": RPC, "market": market_observation(market, mint) if market_error is None else {"status": "unknown", "reason": market_error}, "chain": chain_observation(rpc) if rpc_error is None else {"status": "unknown", "reason": rpc_error}, "limitations": ["Observations are not an audit or safety rating.", "CoinGecko response may lag; upstream freshness is not verified.", "Holder concentration, liquidity lock and Token-2022 extensions are not analyzed.", "Authority presence is not proof of malicious intent."]}


def signals(report, threshold):
    result = []
    change = report.get("change", {})
    if change.get("status") == "observed":
        try:
            pct = Decimal(change["liquidity_change_pct_exact"])
            if pct <= -threshold:
                result.append({"type": "liquidity_drop", "change_pct": str(pct), "threshold_pct": str(threshold), "meaning": "Observed decline in same pool, not proof of an exploit."})
        except (DecimalException, KeyError, TypeError):
            pass
    if report.get("market", {}).get("status") != "observed":
        result.append({"type": "data_unavailable", "source": "CoinGecko", "reason": report.get("market", {}).get("reason", "unknown")})
    if report.get("chain", {}).get("status") != "observed":
        result.append({"type": "data_unavailable", "source": "Solana", "reason": report.get("chain", {}).get("reason", "unknown")})
    return result


def baseline_eligible(report):
    market = report.get("market")
    if not isinstance(market, dict) or market.get("status") != "observed" or not market.get("pool_address"):
        return False
    val = number(market.get("liquidity_usd"))
    return val is not None and Decimal(val) > 0


def atomic_write(path, text):
    directory = os.path.dirname(os.path.abspath(path))
    fd, temp_path = tempfile.mkstemp(prefix=".scout-", dir=directory, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


def main():
    parser = argparse.ArgumentParser(description="Read-only Solana token observation")
    parser.add_argument("mint", help="Solana token mint address")
    parser.add_argument("--previous", help="previous JSON report")
    parser.add_argument("--output", help="write JSON report to this file")
    parser.add_argument("--watch", type=int, metavar="SECONDS", help="repeat every 60–86400 seconds until interrupted")
    parser.add_argument("--count", type=int, default=0, help="stop after this many checks (0 means no limit; with --watch only)")
    parser.add_argument("--drop-percent", type=int, default=20, help="report same-pool liquidity decline at or above this percent")
    args = parser.parse_args()
    if not valid_mint(args.mint):
        parser.error("mint must be 32–44 base58 characters")
    if args.watch is not None and not 60 <= args.watch <= 86400:
        parser.error("--watch must be between 60 and 86400 seconds")
    if args.count < 0 or (args.count and args.watch is None) or not 1 <= args.drop_percent <= 100:
        parser.error("invalid --count or --drop-percent")
    previous = None
    if args.previous:
        try:
            with open(args.previous, encoding="utf-8") as f:
                previous = json.load(f)
        except (OSError, ValueError):
            parser.error("cannot read baseline JSON")
    checks = 0
    last_drop = None
    exit_code = 0
    try:
        while True:
            report = collect(args.mint)
            report["change"] = changes(report, previous)
            report["signals"] = signals(report, Decimal(args.drop_percent))
            drop = next((x for x in report["signals"] if x["type"] == "liquidity_drop"), None)
            signature = (report["market"].get("pool_address"), report["market"].get("liquidity_usd")) if drop else None
            if signature is not None and signature == last_drop:
                report["signals"] = [x for x in report["signals"] if x["type"] != "liquidity_drop"]
            if report["market"].get("status") == "observed":
                last_drop = signature
            text = json.dumps(report, ensure_ascii=False, indent=2)
            if args.output and baseline_eligible(report):
                atomic_write(args.output, text)
            print(text, flush=True)
            checks += 1
            exit_code = 0 if report["market"]["status"] == "observed" and report["chain"]["status"] == "observed" else 1
            # Preserve a known-good baseline through partial outages, never compare different pools.
            if baseline_eligible(report):
                previous = report
            if args.watch is None or (args.count and checks >= args.count):
                return exit_code
            time.sleep(args.watch)
    except KeyboardInterrupt:
        return exit_code

if __name__ == "__main__":
    sys.exit(main())
