"""Read-only, pinned-pool Solana monitoring with persistent evidence."""
import argparse
import datetime as dt
import html
import http.client
import math
from email.utils import parsedate_to_datetime
import random
from fractions import Fraction
import json
import os
import sqlite3
import ssl
import sys
import time
import tempfile
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import uuid
from decimal import Decimal, InvalidOperation, DecimalException
from pathlib import Path
from scout import valid_mint

NETWORK = "solana-mainnet"
RPC = "https://api.mainnet-beta.solana.com"
DEMO = "https://api.coingecko.com/api/v3"
PRO = "https://pro-api.coingecko.com/api/v3"
MAX_BYTES = 2_000_000
SCHEMA = 1
TOKEN_PROGRAMS = {"TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA": "SPL Token", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb": "Token-2022"}

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()

def parse_time(s):
    if not isinstance(s, str):
        raise ValueError("missing timestamp")
    t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("timestamp has no timezone")
    return t.astimezone(dt.timezone.utc)

def numeric(value):
    try:
        if isinstance(value, bool) or value is None:
            return None
        if len(str(value)) > 64:
            return None
        d = Decimal(str(value))
        if not d.is_finite() or d < 0 or abs(d.adjusted()) > 50:
            return None
        return str(d)
    except (InvalidOperation, ValueError, TypeError):
        return None

def source_config():
    pro, demo = os.getenv("COINGECKO_PRO_API_KEY"), os.getenv("COINGECKO_DEMO_API_KEY")
    if pro:
        return PRO, {"x-cg-pro-api-key": pro}
    if demo:
        return DEMO, {"x-cg-demo-api-key": demo}
    return DEMO, {}

def request(url, payload=None, headers=None, ca_file=None):
    started = now()
    parts = urlsplit(url)
    hosts = {"api.coingecko.com", "pro-api.coingecko.com", "api.mainnet-beta.solana.com"}
    if parts.scheme != "https" or parts.netloc not in hosts or parts.query or parts.fragment:
        return {"status": "error", "started_at": started, "fetched_at": now(), "url": "blocked", "error": "provider URL not allowed", "attempts": 0}
    if ca_file is not None and parts.netloc != "api.mainnet-beta.solana.com":
        return {"status": "error", "started_at": started, "fetched_at": now(), "url": "blocked", "error": "custom CA restricted to Solana", "attempts": 0}
    if parts.netloc == "api.mainnet-beta.solana.com":
        if parts.path not in ("", "/") or not isinstance(payload, dict) or payload.get("method") != "getAccountInfo":
            return {"status": "error", "started_at": started, "fetched_at": now(), "url": "blocked", "error": "RPC method not allowed", "attempts": 0}
    elif payload is not None or not parts.path.startswith("/api/v3/onchain/networks/solana/"):
        return {"status": "error", "started_at": started, "fetched_at": now(), "url": "blocked", "error": "provider path not allowed", "attempts": 0}
    request_data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=request_data, headers={"Accept": "application/json", "Content-Type": "application/json", **(headers or {})})
    for attempt in range(2):
        try:
            handlers = [NoRedirect]
            if ca_file is not None:
                context = ssl.create_default_context(cafile=ca_file)
                handlers.append(urllib.request.HTTPSHandler(context=context))
            with urllib.request.build_opener(*handlers).open(req, timeout=12) as r:
                raw = r.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES:
                    raise ValueError("response too large")
                body = json.loads(raw, parse_float=Decimal)
            return {"status": "ok", "started_at": started, "fetched_at": now(), "url": url, "body": body, "attempts": attempt + 1}
        except urllib.error.HTTPError as e:
            retry = e.code == 429 or 500 <= e.code <= 599
            if retry and attempt == 0:
                header = e.headers.get("Retry-After") if e.headers else None
                wait = 1.0
                if header is not None:
                    try:
                        try:
                            wait = float(header)
                        except ValueError:
                            retry_at = parsedate_to_datetime(header)
                            if retry_at.tzinfo is None:
                                raise ValueError("Retry-After date lacks timezone")
                            wait = (retry_at - dt.datetime.now(dt.timezone.utc)).total_seconds()
                        if not math.isfinite(wait):
                            raise ValueError("invalid Retry-After")
                        wait = max(0.0, wait)
                    except (ValueError, TypeError, OverflowError):
                        wait = None
                # Never retry earlier than requested; stop rather than block >10s.
                if wait is not None and wait <= 10:
                    time.sleep(wait + random.uniform(0, 0.2))
                    continue
                return {"status": "error", "started_at": started, "fetched_at": now(), "url": url, "error": f"HTTP {e.code}", "attempts": attempt + 1, "retry_deferred": True}
            return {"status": "error", "started_at": started, "fetched_at": now(), "url": url, "error": f"HTTP {e.code}", "attempts": attempt + 1}
        except urllib.error.URLError as e:
            reason_type = type(e.reason).__name__
            verify_code = getattr(e.reason, "verify_code", None)
            code_suffix = "; verify_code=" + str(verify_code) if isinstance(verify_code, int) else ""
            return {"status": "error", "started_at": started, "fetched_at": now(), "url": url, "error": "network error (" + reason_type + code_suffix + ")", "attempts": attempt + 1}
        except (TimeoutError, OSError, ValueError, UnicodeError, http.client.HTTPException, RecursionError, DecimalException) as e:
            return {"status": "error", "started_at": started, "fetched_at": now(), "url": url, "error": "request or response error (" + type(e).__name__ + ")", "attempts": attempt + 1}

def parse_pool(body, mint, pool):
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        return {"status": "unknown", "reason": "pool response missing"}
    attrs, rel = data.get("attributes"), data.get("relationships")
    if not isinstance(attrs, dict) or not isinstance(rel, dict):
        return {"status": "unknown", "reason": "pool attributes or relationships missing"}
    if data.get("id") != f"solana_{pool}" or attrs.get("address") != pool:
        return {"status": "unknown", "reason": "pool identity mismatch"}
    token_ids = []
    for name in ("base_token", "quote_token"):
        item = rel.get(name)
        item = item.get("data") if isinstance(item, dict) else None
        if isinstance(item, dict):
            token_ids.append(item.get("id"))
    if f"solana_{mint}" not in token_ids:
        return {"status": "unknown", "reason": "mint not verified in pool"}
    liquidity = numeric(attrs.get("reserve_in_usd"))
    volume = attrs.get("volume_usd")
    volume = numeric(volume.get("h24")) if isinstance(volume, dict) else None
    return {"status": "ok" if liquidity is not None else "partial", "name": str(attrs.get("name") or "")[:200], "pool": pool, "liquidity_usd": liquidity, "liquidity_status": "ok" if liquidity is not None else "unknown", "volume_24h_usd": volume, "volume_status": "ok" if volume is not None else "unknown", "upstream_freshness": "unknown", "source_updated_at": None}

def parse_chain(body):
    try:
        if body.get("jsonrpc") != "2.0" or body.get("id") != 1:
            return {"status": "unknown", "reason": "invalid RPC envelope"}
        result = body["result"]
        slot, account = result["context"]["slot"], result["value"]
        if isinstance(slot, bool) or not isinstance(slot, int) or slot < 0 or not isinstance(account, dict):
            return {"status": "unknown", "reason": "mint account unavailable"}
        if account.get("owner") not in TOKEN_PROGRAMS:
            return {"status": "unknown", "reason": "unsupported token program", "slot": slot}
        parsed = account["data"]["parsed"]
        info = parsed["info"]
        if parsed["type"] != "mint" or not isinstance(info, dict) or "mintAuthority" not in info or "freezeAuthority" not in info:
            raise ValueError("invalid mint")
        if any(value is not None and (not isinstance(value, str) or not valid_mint(value)) for value in (info["mintAuthority"], info["freezeAuthority"])):
            return {"status": "unknown", "reason": "invalid authority address", "slot": slot}
        if not isinstance(info.get("decimals"), int) or isinstance(info.get("decimals"), bool) or not 0 <= info["decimals"] <= 255 or not isinstance(info.get("supply"), str) or not info["supply"].isdigit():
            return {"status": "unknown", "reason": "invalid supply or decimals", "slot": slot}
        return {"status": "ok", "slot": slot, "commitment": "finalized", "program": account.get("owner"), "program_kind": TOKEN_PROGRAMS[account["owner"]], "mint_authority_present": info["mintAuthority"] is not None, "freeze_authority_present": info["freezeAuthority"] is not None, "decimals": info.get("decimals"), "supply_raw": info.get("supply"), "extensions": "unknown: not evaluated"}
    except (KeyError, TypeError, ValueError, AttributeError):
        return {"status": "unknown", "reason": "invalid, unsupported or unparsed RPC response"}

def collect(mint, pool, solana_cafile=None):
    base, headers = source_config()
    market_url = f"{base}/onchain/networks/solana/pools/{pool}"
    market = request(market_url, headers=headers)
    chain = request(RPC, payload={"jsonrpc": "2.0", "id": 1, "method": "getAccountInfo", "params": [mint, {"encoding": "jsonParsed", "commitment": "finalized"}]}, ca_file=solana_cafile)
    market_value = parse_pool(market.pop("body"), mint, pool) if market["status"] == "ok" else {"status": "error", "reason": market.get("error")}
    chain_value = parse_chain(chain.pop("body")) if chain["status"] == "ok" else {"status": "error", "reason": chain.get("error")}
    return {"cycle_id": str(uuid.uuid4()), "network": NETWORK, "mint": mint, "pool": pool, "market": {**market, "value": market_value}, "chain": {**chain, "value": chain_value}, "completed_at": now()}

def evaluate(previous, current, threshold, max_gap, tolerance=5):
    """Compare consecutive valid snapshots. Returns event kind + payload or reason."""
    if previous is None:
        return {"status": "unknown", "reason": "no baseline"}, None
    for key in ("network", "mint", "pool"):
        if previous.get(key) != current.get(key):
            return {"status": "unknown", "reason": "identity mismatch"}, None
    try:
        if previous["market"]["url"] != current["market"]["url"]:
            return {"status": "unknown", "reason": "source mismatch"}, None
        a = previous["market"]["value"]; b = current["market"]["value"]
        if a["liquidity_status"] != "ok" or b["liquidity_status"] != "ok":
            raise ValueError("missing liquidity")
        old, new = Decimal(a["liquidity_usd"]), Decimal(b["liquidity_usd"])
        ta = parse_time(previous["market"]["fetched_at"]); tb = parse_time(current["market"]["fetched_at"])
        gap = (tb - ta).total_seconds()
        if a.get("upstream_freshness") == "stale" or b.get("upstream_freshness") == "stale":
            return {"status": "unknown", "reason": "stale source data"}, None
        if gap <= 0 or gap > max_gap or tb > dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=tolerance):
            reason = "recovery_unverified" if old == 0 and new > 0 and gap > max_gap else "time gap or clock skew"
            return {"status": "unknown", "reason": reason, "gap_seconds": gap}, None
        common = {"baseline_cycle_id": previous["cycle_id"], "current_cycle_id": current["cycle_id"], "gap_seconds": gap, "threshold_pct": str(threshold), "upstream_freshness": "unknown"}
        if old == 0:
            if new > 0:
                return {"status": "ok", "reason": "recovery from zero; percentage undefined", **common}, {"type": "zero_recovery", **common}
            return {"status": "ok", "reason": "zero unchanged", **common}, None
        diff = (Fraction(new) - Fraction(old)) * 100 / Fraction(old)
        comparison = {"status": "ok", "delta_pct_exact": str(diff), "delta_format": "exact rational percent", **common}
        event = {"type": "liquidity_drop", "delta_pct_exact": str(diff), "delta_format": "exact rational percent", **common} if diff <= -Fraction(threshold) else None
        return comparison, event
    except (KeyError, TypeError, ValueError, DecimalException):
        return {"status": "unknown", "reason": "invalid baseline or values"}, None

def eligible(report):
    val = report.get("market", {}).get("value", {})
    return val.get("liquidity_status") == "ok" and val.get("upstream_freshness") != "stale"


def quality(report):
    market = report.get("market", {}).get("value", {})
    chain = report.get("chain", {}).get("value", {})
    if report.get("integrity") == "invalid_time":
        return "partial"
    if market.get("upstream_freshness") == "stale":
        return "stale"
    if market.get("status") == "ok" and market.get("volume_status") == "ok" and chain.get("status") == "ok":
        return "ok"
    return "partial"

class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=5)
        self.db.execute("PRAGMA foreign_keys=ON")
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS meta (schema_version INTEGER NOT NULL)")
            row = self.db.execute("SELECT schema_version FROM meta LIMIT 1").fetchone()
            if row is None:
                self.db.execute("INSERT INTO meta VALUES (?)", (SCHEMA,))
            elif row[0] != SCHEMA:
                raise ValueError("unsupported database schema")
            self.db.execute("CREATE TABLE IF NOT EXISTS cycles (id TEXT PRIMARY KEY, network TEXT NOT NULL, mint TEXT NOT NULL, pool TEXT NOT NULL, completed_at TEXT NOT NULL, valid INTEGER NOT NULL, report_json TEXT NOT NULL)")
            self.db.execute("CREATE INDEX IF NOT EXISTS cycles_watch ON cycles(network,mint,pool,valid)")
            self.db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, watch TEXT NOT NULL, rule_version INTEGER NOT NULL, event_type TEXT NOT NULL, baseline_id TEXT NOT NULL, current_id TEXT NOT NULL, payload_json TEXT NOT NULL, UNIQUE(watch,rule_version,event_type,baseline_id,current_id))")
    def last_valid(self, mint, pool):
        row = self.db.execute("SELECT report_json FROM cycles WHERE network=? AND mint=? AND pool=? AND valid=1 ORDER BY rowid DESC LIMIT 1", (NETWORK, mint, pool)).fetchone()
        return json.loads(row[0]) if row else None
    def process(self, report, threshold, max_gap):
        # Acquire writer lock before selecting the latest baseline: concurrent runs remain adjacent.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            existing = self.db.execute("SELECT report_json FROM cycles WHERE id=?", (report["cycle_id"],)).fetchone()
            if existing:
                stored = json.loads(existing[0])
                if any(stored.get(k) != report.get(k) for k in ("network", "mint", "pool")):
                    raise ValueError("cycle id already used for another watch")
                report.clear(); report.update(stored)
                self.db.commit()
                return
            prior_row = self.db.execute("SELECT report_json FROM cycles WHERE network=? AND mint=? AND pool=? ORDER BY rowid DESC LIMIT 1", (NETWORK, report["mint"], report["pool"])).fetchone()
            prior = json.loads(prior_row[0]) if prior_row else None
            previous = self.last_valid(report["mint"], report["pool"])
            promotable = eligible(report)
            if promotable:
                try:
                    current_time = parse_time(report["market"]["fetched_at"])
                    if current_time > dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=5) or (previous and current_time <= parse_time(previous["market"]["fetched_at"])):
                        promotable = False
                except (ValueError, KeyError, TypeError):
                    promotable = False
                if not promotable:
                    report["integrity"] = "invalid_time"
            comparison, event = evaluate(previous, report, Decimal(threshold), max_gap) if promotable else ({"status": "unknown", "reason": "current liquidity unavailable"}, None)
            report["comparison"] = comparison
            report["aggregate_status"] = quality(report)
            events = [event] if event else []
            if prior and quality(prior) != quality(report):
                events.append({"type": "data_restored" if quality(report) == "ok" else "data_degraded", "baseline_cycle_id": prior["cycle_id"], "current_cycle_id": report["cycle_id"], "upstream_freshness": "unknown"})
            report["events"] = events
            self.save(report, events, threshold, max_gap, promotable)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def save(self, report, events, threshold, max_gap, promotable):
        watch = f"{NETWORK}:{report['mint']}:{report['pool']}"
        report["rule_config"] = {"version": 1, "threshold_pct": str(threshold), "max_gap_seconds": max_gap}
        self.db.execute("INSERT INTO cycles VALUES (?,?,?,?,?,?,?)", (report["cycle_id"], report["network"], report["mint"], report["pool"], report["completed_at"], int(promotable), json.dumps(report)))
        for event in events or []:
            self.db.execute("INSERT OR IGNORE INTO events(watch,rule_version,event_type,baseline_id,current_id,payload_json) VALUES (?,?,?,?,?,?)", (watch, 1, event["type"], event["baseline_cycle_id"], event["current_cycle_id"], json.dumps(event)))
    def history(self, mint, pool, limit=50):
        return [json.loads(r[0]) for r in self.db.execute("SELECT report_json FROM cycles WHERE network=? AND mint=? AND pool=? ORDER BY rowid DESC LIMIT ?", (NETWORK, mint, pool, limit))]
    def close(self):
        self.db.close()

def write_html_atomic(path, data):
    directory = str(Path(path).resolve().parent)
    fd, temporary = tempfile.mkstemp(prefix=".scout-report-", dir=directory, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(data)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def html_report(rows):
    esc = lambda x: html.escape(str(x), quote=True)
    parts = ['<!doctype html><html lang="en"><meta charset="utf-8"><title>Solana Risk Scout</title><style>body{font:16px system-ui;max-width:1000px;margin:3em auto;padding:0 1em;background:#101c2e;color:#e7eef8}table{border-collapse:collapse;width:100%}td,th{padding:.7em;text-align:left;border-bottom:1px solid #42506a}code{overflow-wrap:anywhere} .note{color:#f5c778}</style><h1>Solana Risk Scout</h1><p class="note">Read-only evidence. CoinGecko upstream freshness is unknown. Not a safety rating.</p>']
    if not rows:
        parts.append("<p>No observations saved.</p>")
    else:
        first = rows[0]
        parts.append(f"<p><strong>Latest state: {esc(first.get('aggregate_status', 'unknown'))}</strong><br>CoinGecko: {esc(first['market']['value'].get('status'))} — {esc(first['market']['value'].get('reason', 'available'))}<br>Solana: {esc(first['chain']['value'].get('status'))} — {esc(first['chain']['value'].get('reason', 'available'))}</p>")
        market_value = first['market']['value']
        chain_value = first['chain']['value']
        def fact(value):
            return 'unknown' if value is None else str(value)
        parts.append(f"<p>Pool name: {esc(market_value.get('name', 'unknown'))}<br>Mint <code>{esc(first['mint'])}</code><br>Pool <code>{esc(first['pool'])}</code></p>")
        parts.append(f"<h2>Latest observation</h2><p>CoinGecko liquidity (USD): {esc(fact(market_value.get('liquidity_usd')))}<br>CoinGecko 24h volume (USD): {esc(fact(market_value.get('volume_24h_usd')))}<br>Solana finalized slot: {esc(fact(chain_value.get('slot')))}<br>Mint authority present: {esc(fact(chain_value.get('mint_authority_present')))}<br>Freeze authority present: {esc(fact(chain_value.get('freeze_authority_present')))}</p>")
        parts.append('<p class="note">Static export: this report does not update automatically. Authority presence alone is not a safety assessment; holder concentration, liquidity lock and Token-2022 extensions are not evaluated.</p>')
        parts.append('<table><thead><tr><th>Fetched UTC</th><th>Liquidity USD</th><th>Market status</th><th>Solana slot</th><th>Change (exact %)</th></tr></thead><tbody>')
        for r in rows:
            m=r['market']; c=r['chain']; v=m['value']; comp=r.get('comparison', {})
            if 'delta_pct_exact' in comp:
                change = f"{comp['delta_pct_exact']}% (exact rational percent; baseline cycle: {comp.get('baseline_cycle_id', 'unknown')}; gap: {comp.get('gap_seconds', 'unknown')} s)"
            else:
                change = comp.get('reason', 'unknown')
            parts.append(f"<tr><td>{esc(m['fetched_at'])}</td><td>{esc(v.get('liquidity_usd', 'unknown'))}</td><td>{esc(v.get('status'))}</td><td>{esc(c['value'].get('slot', 'unknown'))}</td><td>{esc(change)}</td></tr>")
        parts.append('</tbody></table>')
        parts.append('<h2>Evidence and limitations</h2><p>Liquidity is for this exact pool, not all token liquidity. Unknown data is not zero. No trading, wallet access or transaction signing.</p>')
        parts.append(f"<p>Source: <code>{esc(first['market']['url'])}</code><br>Solana: <code>{esc(first['chain']['url'])}</code></p>")
        parts.append('<h2>Recorded signals in displayed history</h2><pre>' + esc(json.dumps([e for row in rows for e in row.get('events', [])], indent=2)) + '</pre>')
    return ''.join(parts) + '</html>'

def main(argv=None):
    parser=argparse.ArgumentParser(description="Pinned-pool read-only Solana monitor")
    subs=parser.add_subparsers(dest="command", required=True)
    d=subs.add_parser("discover", help="show token pool candidates; first response page only")
    d.add_argument("mint")
    run=subs.add_parser("run", help="monitor an explicitly selected pool")
    run.add_argument("mint"); run.add_argument("--pool", required=True); run.add_argument("--db", default="scout.db")
    run.add_argument("--solana-use-certifi", action="store_true", help="use the already installed certifi public CA bundle for Solana TLS; verification remains enabled")
    run.add_argument("--interval", type=int, default=300); run.add_argument("--count", type=int, default=1); run.add_argument("--drop-percent", type=int, default=20); run.add_argument("--max-gap", type=int, default=None)
    render=subs.add_parser("report", help="export stored history to local HTML")
    render.add_argument("mint"); render.add_argument("--pool", required=True); render.add_argument("--db", default="scout.db"); render.add_argument("--output", required=True)
    args=parser.parse_args(argv)
    if not valid_mint(args.mint) or (hasattr(args, "pool") and not valid_mint(args.pool)):
        parser.error("mint and pool must be 32-byte base58 addresses")
    if args.command == "discover":
        base, headers=source_config(); url=f"{base}/onchain/networks/solana/tokens/{args.mint}/pools"
        res=request(url, headers=headers); body=res.pop("body", None)
        if res["status"] != "ok":
            print(json.dumps(res)); return 3
        pools=body.get("data") if isinstance(body, dict) else None
        if not isinstance(pools, list):
            print(json.dumps({"status": "unknown", "reason": "invalid pool list"})); return 3
        candidates=[]
        for p in pools:
            if not isinstance(p, dict): continue
            address=(p.get("attributes") or {}).get("address") if isinstance(p.get("attributes"), dict) else None
            if not isinstance(address, str) or not valid_mint(address): continue
            v=parse_pool({"data":p}, args.mint, address)
            if v["status"] in ("ok", "partial"): candidates.append(v)
        print(json.dumps({"status":"ok", "candidates":candidates, "source":url, "note":"first response page only; choose a pool explicitly"}, indent=2)); return 0
    if args.command == "run" and (not 60 <= args.interval <= 86400 or args.count < 1 or not 1 <= args.drop_percent <= 100 or (args.max_gap is not None and args.max_gap < 1)):
        parser.error("invalid interval, count or threshold")
    ca_file = None
    if args.command == "run" and args.solana_use_certifi:
        try:
            import certifi
            ca_file = certifi.where()
            ssl.create_default_context(cafile=ca_file)
        except (ImportError, OSError, ssl.SSLError):
            print("certifi CA bundle unavailable; no package was installed", file=sys.stderr)
            return 2
    store = None
    try:
        store=Store(args.db)
        if args.command == "report":
            db_path=Path(args.db).resolve()
            out_path=Path(args.output).resolve()
            protected = [db_path] + [Path(str(db_path)+suffix) for suffix in ("-wal", "-shm", "-journal")]
            if any(out_path == item or (out_path.exists() and item.exists() and os.path.samefile(out_path,item)) for item in protected):
                raise ValueError("output may not overwrite database or sidecar")
            rows=store.history(args.mint,args.pool)
            write_html_atomic(args.output, html_report(rows))
            print(f"Saved {len(rows)} observations to {args.output}"); store.close(); return 0
        result=0
        for i in range(args.count):
            report=collect(args.mint,args.pool,solana_cafile=ca_file)
            store.process(report,args.drop_percent,args.max_gap if args.max_gap is not None else args.interval*2+30)
            print(json.dumps(report,indent=2),flush=True)
            result=0 if quality(report) == "ok" else 3
            if i+1 < args.count:
                if report['market'].get('error') in ('HTTP 401','HTTP 403','HTTP 429') or report['market'].get('retry_deferred'):
                    return 3
                time.sleep(args.interval)
        store.close(); return result
    except (sqlite3.Error, OSError, ValueError) as exc:
        print(f"storage or configuration error: {type(exc).__name__}",file=sys.stderr); return 4
    except KeyboardInterrupt:
        return 0
    finally:
        if store is not None:
            store.close()

if __name__ == "__main__":
    sys.exit(main())
