# 14 — W8 Trade Alerts: every paper entry and exit on the phone (Phase 1: Spec & Tool Verification)

Status: **APPROVED at Gate 1 (2026-12-07)**, with operator decisions D1–D3 recorded in §6.
Origin: the operator asked (2026-12-07) for the trader to "run 24/7, seeing each trade that it runs", with
Hyperliquid as the candidate venue. The operator approved step 1: 24/7 **paper** trading with a phone alert for
every trade. The live venue and spot vs perps (spec 01 §2.1) stay **undecided**. W8 changes no trading behaviour
and writes no exchange adapter.

## 0. Goal

1. Every fill the trader records (entry, stop, take-profit, flatten) reaches the operator's phone within about
   10 s, clearly labelled **PAPER**.
2. Exit messages carry the round-trip result (net P&L after fees and modelled slippage, hold time, exit reason),
   computed with the same arithmetic the dashboard uses, so the phone and the dashboard never disagree.
3. Mode changes that stop or limit trading (HALTED, DEGRADED, REDUCE_ONLY, PAUSED_DAILY, and back to RUNNING) are
   pushed too, at high priority (decision D2).

## 1. Non-negotiable invariants

| # | Invariant | How it is enforced and tested |
|---|---|---|
| T1 | The notifier is **outside the hot path**. The trader does no network I/O for alerts, and a dead or slow ntfy can never delay a decision or an order. | A separate process (`ta-tradebot.service`). It reads the journal **read-only** through `src.dashboard.reader.connect_ro`. Import-boundary test: it never imports `src.execution`, `src.trader`, `src.risk` or `src.reflex`. |
| T2 | **Read-only** on trading state. It cannot place orders, change config or touch the kill switch. | It writes only its own cursor file in `TA_OPS_STATE_DIR` (AST test like W5 I1). systemd: `ProtectSystem=strict`, `ReadOnlyPaths=/var/lib/tradingagents`, `ReadWritePaths=/var/lib/tradingagents/ops`, `IPAddressAllow=localhost`. |
| T3 | **No flood on first start or after a long outage.** | First start sets the cursor to the current newest fill and sends one "watching from now" line. If more than `TA_TRADES_BURST_MAX` (default 10) fills are pending, one summary message replaces them (count, symbols, net P&L of the trades that closed). |
| T4 | **At-least-once, never silent loss.** | The cursor `(fill ts, fill rowid)` moves forward only after ntfy accepts the message (fsync + atomic replace, same as `digest._mark_sent`). A crash between sending and saving may repeat one message, and that is accepted. Each message carries the `fill_id` so a repeat is recognisable. |
| T5 | **Numbers match the dashboard.** | Exit P&L comes from `src.dashboard.reader.rebuild_trades` (no second implementation). Parity test: same fills → same net P&L as the dashboard snapshot. |
| T6 | **Mode is never misreported.** Every message is prefixed `PAPER` or `LIVE` from the trader's own record, never from the notifier's config. | Read from `mode_transitions` / `trader_state`. In this build LIVE is unreachable, so a `LIVE` label indicates a bug and is tested to never occur with a paper journal. |
| T7 | Secrets never appear in logs, messages or exceptions (W5 I6). | Token in `/etc/tradingagents/ops.env` (0600). Errors are logged as exception **type** only. Test: the token string never appears in captured output. |
| T8 | **Opt-in.** No token → the unit logs one line and exits 0. | Same pattern as `ta-digest` / `ta-alert@`. |
| T9 | Least privilege on ntfy. | A new ntfy user `ta-trades` with **write-only** access to its topic, and its own token (W5: ntfy tokens carry the user's full rights). |

## 2. Tool verification

- **ntfy:** no new facts are needed. W8 reuses what spec 09 §2.1 verified on 2026-12-07 (publish = `POST /<topic>`,
  `Title` / `Priority` / `Tags` headers, Bearer token, 4,096-byte body limit, visitor bucket of 60 requests
  refilled one per 5 s). Per-trade volume is far below that bucket: the bracket allows at most a few fills per
  symbol per hour. The burst cap (T3) covers replays.
- **Journal (read from the code, 2026-12-07):** `fills(fill_id, client_order_id, symbol, ts, json)` holds
  `FillRecord` JSON (side, qty, price, fee, liquidity, ts). `orders(client_order_id, decision_id, leg, status, json)`
  gives the leg (`entry` / `stop` / `tp` / flatten). `mode_transitions(ts, to_mode, reason)` gives mode changes.
  `rebuild_trades()` closes a trade when the position returns to flat.
- **Stop / take-profit prices on the entry message:** the `stop` and `tp` rows in `orders` with the same
  `decision_id` hold `trigger_px` / `limit_px` (`OrderPayload.protective`). If a row is missing, the line is left
  out and **no value is invented**.
- **Signal line:** `decisions.source` + `decisions.confidence`. This is Jev's dispersion measure, not a win
  probability (CLAUDE.md), so it is labelled `conf` and never `p`.

## 3. Messages (plain text, one per event, each well under 1 KiB)

```
Title:  PAPER · BTC LONG opened
Body:   0.0123 @ 97,250.0 (taker) · fee $0.54
        stop 95,800.0 · TP 100,150.0 · signal jev, conf 0.86
        fill f-000123
```
```
Title:  PAPER · BTC LONG closed (tp) · +$34.20
Body:   exit 100,150.0 · entry 97,250.0 · held 3h12m
        net +$34.20 after $1.08 fees, $0.40 slippage
        equity $10,034.20 · day +$34.20 · fill f-000124
```
```
Title:  PAPER · trader HALTED            (Priority: urgent)
Body:   reason: G0_KILL_SWITCH · 2026-12-07 14:03:11Z
```
The prices above are illustrative placeholders, not market data. Priority is `default` for fills, `high` for an
exit at the stop, and `urgent` for HALTED.

## 4. Running 24/7 (no new code, a deployment checklist)

The 24/7 runtime already exists (`deploy/ubuntu/README.md`): `ta-recorder` + `ta-trader` (paper, Hyperliquid
public feed) + `ta-nightly` + the W5 ntfy/phone setup. W8 adds `ta-tradebot.service` (`Restart=always`, small
`MemoryMax`) and one ntfy user and topic. The Windows laptop is still not a 24/7 host (spec 01 §9 item 10).

## 5. Out of scope

- Any Hyperliquid authenticated or trading code (adapter, signing, API wallet). Blocked on decision A
  (spot vs perps) and the venue ADR.
- Phone commands other than W5's `/kill`. The alert topic is **output only**.
- Alerts for gate rejections or held decisions. These would be noisy, and the dashboard reason log already shows them.

## 6. Operator decisions

| # | Question | Recommendation |
|---|---|---|
| D1 | Topic: new `ta-trades` topic, or reuse `ta-ops` (digest + kill confirmations)? | **DECIDED: new `ta-trades`.** |
| D2 | Push mode changes (HALT, DEGRADED, REDUCE_ONLY, daily pause, resume) too? | **DECIDED: yes.** |
| D3 | Is the Ubuntu host already running `ta-trader` (paper) and the W5 ntfy/phone setup? | **Yes, running 24/7** (operator, 2026-12-07). Phase 6 is an add-on install, not a fresh deploy. |

## Appendix A — Hyperliquid API facts recorded for the later venue ADR (not used by W8)

Read 2026-12-07 from hyperliquid.gitbook.io (for-developers/api, nonces-and-api-wallets, exchange-endpoint,
rate-limits-and-user-limits, trading/fees, onboarding/testnet-faucet):
- REST mainnet `https://api.hyperliquid.xyz`, testnet `https://api.hyperliquid-testnet.xyz`. Official SDK
  `github.com/hyperliquid-dex/hyperliquid-python-sdk` (the docs point to it for signature code).
- A master account (e.g. a MetaMask address) approves **API wallets** that "are only used to sign". Whether an
  API wallet can withdraw is **not stated** in the pages read: **[UNVERIFIED]**, verify on testnet before any
  live decision. Do not reuse deregistered API-wallet addresses (pruned nonces allow replay).
- Orders: limit `Alo` / `Ioc` / `Gtc`, trigger TP/SL, reduce-only, 128-bit hex `cloid`, `cancelByCloid`,
  `scheduleCancel`. Spot assets are `10000 + spotMeta index`. Minimum order value appears as $10 in an error example.
- Base fees: perps 1.5 bp maker / 4.5 bp taker; spot 4 bp maker / 7 bp taker (14-day volume tiers; spot volume
  counts double).
- Testnet faucet: 1,000 mock USDC, only for an address that has deposited on mainnet.
- Restricted jurisdictions: not stated in the docs. The operator reports having read the terms (2026-12-07) and
  confirmed UK use is permitted. This is the operator's determination, not verified here.
