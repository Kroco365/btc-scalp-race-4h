# BTC Scalp Race — Drift Rider

[![make.fun bounty](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)
[![make.fun rank](https://make.fun/badge/btc-race-4h-20261129-1500/Kroco365/btc-scalp-race-4h/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)
[![make.fun reward](https://make.fun/badge/btc-race-4h-20261129-1500/Kroco365/btc-scalp-race-4h/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)

**Drift Rider** is a trading bot for the make.fun BTC scalp race: it reads
one closed 1-minute bar of Coinbase Wrapped BTC (cbBTC, Orca Whirlpool on
Solana) at a time and answers with buy/sell orders. Every order fills at
the next bar's open, charged 4 bps fee + 2 bps slippage + its own price
impact. It starts with $1,000 paper money and is long only — no shorts,
no leverage.

Entry for the make.fun bounty [BTC scalp race](https://make.fun/bounty/btc-race-4h-20261129-1500).
The live race runs Mon 30 Nov 2026 22:15–02:15 WIB (15:15–19:15 UTC),
240 one-minute bars of cbBTC.

## Strategy

The dev window is a quiet, choppy market: one-minute moves average about
6 bps while a full round trip costs about 15 bps, so frequent trading
loses money and the underlying drift (+1.04% over the window) is where the
profit is. The bot is therefore long biased and trades sparingly:

- **Core ($600):** buy on the first EMA(20) > EMA(60) cross after bar 62,
  or at bar 120 at the latest, and hold to the end of the window. A
  disaster stop at −250 bps from the leg's peak only guards against a
  crash.
- **Scalp legs ($125 each, at most 3 open, total position capped at $950):**
  - `dip` — a 1-bar drop of ≥15 bps; take profit +15, stop −25, max 30 bars.
  - `dip2` — a 2-bar drop of ≥20 bps; take profit +20, stop −25, max 40 bars.
  - `rise` — a 1-bar rise of ≥20 bps; take profit +20, stop −25, max 20 bars.
  - `dipL` — a 1-bar drop of ≥15 bps; take profit +60, stop −80, max 240 bars.
  - `down3L` — three down bars in a row; take profit +60, stop −80, max 240 bars.
- One leg per kind; a leg exits on take-profit, stop or maximum hold, and
  is only removed when the harness confirms the sell fill — a rejected
  sell leaves the leg tracked so it can be retried.

Why $125 legs and not $100: a $100 leg is worth $99.96 after the buy fee,
so a sell after any down move falls below the $100 minimum notional and
is rejected forever. At $125 a leg still sells cleanly after its widest
stop (−80 bps, about $124).

## Protocol

`main.py` speaks `agent-fun/bars-replay/v1`: newline-delimited JSON on
stdin and stdout, one reply per batch echoing its `seq`. Standard library
only, deterministic — no clock, no environment, no randomness, no network,
no files outside the repository.

## Dev grade (official grade-local, process driver)

- **Net PnL: +$3.08** (passes the dev gate: above $0)
- **Trades: 41** (guardrail ≥20 met on the dev window)
- **Max drawdown: 1.82%** (guardrail ≤25% met)
- **Rejected orders: 0**
- **Net PnL at 2x fees: +$0.49** (still positive if fees doubled)
- **Determinism (L1): reproduced**
- **Constraints: compliant**
- **Grade result sha256:** `bd5af191c37b6a4aa25215fe0b93d5d6f0fc5b34cb3087b58ee0d8605869fb2a`

## Race outlook

The dev trades cluster in volatile stretches and thin out in chop, so
whether the 240-bar race window reaches the 20-trade guardrail depends
on how volatile Monday evening turns out to be. Max drawdown is far
inside the guardrail. If the bot races and meets the guardrails, prizes
go to the 50 highest race PnLs even when some are below $0.
