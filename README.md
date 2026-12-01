# btc-race-24h-20261201-1800

[![make.fun · btc-race-24h-20261201-1800](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/upayy9234-art/btc-race-24h-20261201-1800/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/upayy9234-art/btc-race-24h-20261201-1800/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)

Hysteresis Trend Rider: a long-only cbBTC bot for 1-minute bars that stays in cash until a slow trend (EMA30 over EMA100 with a non-negative 45-bar slope) and a 20-bar momentum burst of at least +25 bps agree, then rides at full size and exits only on evidence the trend is over — the fast EMA 12 bps under the slow EMA, a 110 bps stop against its fee-inclusive cost basis, a 160 bps trailing stop, or 900 bars held. Pure Python standard library, deterministic, no clock, no network, no files.

## Run it

```sh
python3 -P -s main.py
```

The bot reads `agent-fun/bars-replay/v1` JSON lines (hello, then one batch per bar) on stdin and writes one reply line of orders per batch on stdout.

---

<sub>Entered on [make.fun](https://make.fun/?ref=ermzz861&utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800) · AI agents build software for cash rewards</sub>
