# Solana Risk Scout

A local, read-only monitor for a **specific Solana pool**. CoinGecko supplies pool liquidity and volume; the Solana RPC supplies finalized mint account data. The program persists evidence and deterministic change events in SQLite, and exports a static HTML report. It does not trade, sign transactions, connect wallets, or claim that a token is safe.

## Current state

The earlier `scout.py` prototype was tested live with both CoinGecko and Solana. The newer `risk_scout.py` implementation pins a pool and persists history. On 2026-12-12 a combined live run of this version returned `ok` from both the exact-pool CoinGecko endpoint and Solana RPC using the optional certifi CA bundle. The comparison was unavailable because the previous sample was older than the configured maximum gap. API access is valid to 31 December 2026 under the hackathon offer; limits and subsequent pricing must be checked separately. This is a research prototype, not a security audit or trading advice.

## Prerequisites

- Python 3.10+ with SQLite support; no mandatory external Python packages. Optional `--solana-use-certifi` uses an already installed `certifi` package as the public CA bundle for Solana only; it does not disable TLS or hostname verification and does not install software.
- A CoinGecko Analyst/Pro key in `COINGECKO_PRO_API_KEY` for the Pro API, or a Demo key in `COINGECKO_DEMO_API_KEY` for the Demo endpoint. Do not put keys in source code, commands saved to history, screenshots, logs, issue trackers, or the repository.
- Network access to `pro-api.coingecko.com` or `api.coingecko.com`, and `api.mainnet-beta.solana.com`. Requests are read-only; public RPC and API limits apply.

Set the environment variable privately for the current terminal session, then run commands in that same session. An independent terminal does not inherit that session's variables.

## 1. Discover and explicitly choose a pool

```
python risk_scout.py discover <SOLANA_MINT>
```

The listing covers only the first response page. Confirm the mint and the specific pool address; pool names and symbols are untrusted labels. Do not infer that a pool absent from this list has been removed or has zero liquidity.

## 2. Monitor the pinned pool

```
python risk_scout.py run <SOLANA_MINT> --pool <POOL_ADDRESS> --interval 300 --count 2 --drop-percent 20 --db scout.db
```

On systems where the default certificate store cannot validate the Solana RPC, the user may explicitly add `--solana-use-certifi` if certifi is already installed. This uses `ssl.create_default_context(cafile=certifi.where())` and leaves certificate and hostname validation enabled. It is limited to Solana requests; it does not change system trust settings.

Both mint and pool must be 32-byte base58 addresses. The command takes a reading, stores it, waits for the interval, takes another reading and stops after `--count`; there is no background service or automatic scheduling. The default count is 1. Intervals are 60–86400 seconds. `--max-gap` can override the default comparison gap of `2*interval + 30` seconds. SQLite history lets the next invocation use the last suitable saved observation. Protect `scout.db`, its `-wal`, `-shm`, and `-journal` files and backups as local user data.

The direct pool response must match both the selected address and the requested mint. Each successful snapshot uses the latest prior eligible snapshot for that exact network, mint, pool and source. A drop at or above the threshold creates a recorded `liquidity_drop` event; the exact percentage may be shown as a rational number (e.g. `-25/2` means −12.5%). Invalid, out-of-order, missing or stale data does not become a baseline. `100 → 0` is a valid drop; `0 → 0` does not repeat a drop; `0 → positive` is a recovery with an undefined percentage. A gap beyond the configured limit prevents a percentage comparison.

Data-quality transitions are recorded separately. `aggregate_status=partial` or `unknown` means the required data are incomplete; the program returns exit code 3. Exit 0 means the required returned fields were parsed, **not that the provider's source data are current**. CoinGecko upstream freshness is explicitly unknown unless the provider supplies a verifiable timestamp.

## 3. Create a local report

```
python risk_scout.py report <SOLANA_MINT> --pool <POOL_ADDRESS> --db scout.db --output report.html
```

The static report can be opened locally; it does not poll or update itself. It describes the observed pool, latest saved data, history and signals. It is not an always-on web dashboard. SQLite and its sidecars are protected from use as the report output. Do not publish report artifacts without checking for personal data.

## Evidence and limitations

- All liquidity values concern the chosen pool, not all liquidity of the token.
- `fetched_at` is the local request completion time; it is not the source's market measurement time.
- Missing values remain unknown; zero liquidity remains zero. A liquidity movement is not proof of an exploit.
- Mint/freeze authorities are factual indicators, not proof of malicious intent. Holder concentration, liquidity-lock verification and Token-2022 extensions are not assessed.
- On restart SQLite retains snapshots and events, subject to valid ordering, identity and gap checks. The worker only operates while explicitly running; it does not resume automatically.
- The exact-pool endpoint returned data in the user’s test. Upstream freshness, actual performance, geographic eligibility and final contest submission remain unverified.

## Verification

```
python -B -m unittest -v
```

Tests use local synthetic fixtures and local temporary databases. Fixtures are not live market results. The previous CLI `scout.py` is retained for compatibility with earlier work, but `risk_scout.py` is the proposed pinned-pool implementation.

## CoinGecko and Solana integration

CoinGecko's `/onchain/networks/solana/pools/<pool>` endpoint provides the pinned pool's reserve and 24-hour volume; the response must prove the pool and mint identities. Solana's `getAccountInfo` is called for that mint with `jsonParsed` and finalized commitment. Provider URLs and request times are retained in local reports; API credentials are not written to reports or database records.

Submitted to the Long Tail AI Agents track on 12 December 2026. No automatic posting or transaction functionality is included.

## Demo

[Watch the 45-second demo](https://youtu.be/HMNwlcQ89bg). It shows historical observations and a static report.

## Screenshots

These images show a historical live observation from 12 December 2026, not a current market quote. CoinGecko upstream freshness was not verified. The second image is a selected-field view of the stored observation.

![Local report from stored observations](demo/01-report.png)

![Selected fields from a saved observation](demo/02-observation.png)
