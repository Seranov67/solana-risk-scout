# Solana Risk Scout — implementation specification

Read-only monitoring of one explicitly selected Solana mint/pool pair. Current implementation is `risk_scout.py`; `scout.py` is the earlier prototype. The detailed approved architecture and review clarifications are in `ARCHITECTURE-PLAN.uk.md`, particularly §13.

## Delivered in this iteration

- Fixed provider hosts and read-only RPC method, no redirects or credential output.
- Exact pool and mint validation; first-page discovery requires an explicit selection.
- Per-source request timestamps and source status; normalized nullable data and exact rational comparisons.
- Local SQLite snapshots and events, transactional baseline selection, restart persistence, zero and gap handling.
- Local static escaped HTML export and CLI diagnostics.
- Synthetic regression tests and an independent agent review; see `VALIDATION.md`.

## Gates and limits

A combined live run returned ok from both the CoinGecko exact-pool endpoint and Solana RPC with verified TLS using the optional certifi bundle. The latest comparison was unavailable due to the configured maximum gap. API upstream freshness is unknown. There is no automatic background service, trading, wallet connection, transaction signing, claims of token safety, full security audit or published contest entry. Further features and publication are contingent on the approved plan and actual verification results.
