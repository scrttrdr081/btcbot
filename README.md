# BTC paper desk

Paper-only desk for Polymarket BTC 5-minute and 15-minute up/down markets.
It does not place orders. `LIVE_TRADING_ENABLED=true` still raises before any
trading client is constructed.

SQLite and logs live in `data/` (override with `DATA_DIR`). That directory is
not `build`, `dist`, `out`, `target`, or `.cache`.

## Deploy on one Linux machine

Docker:

```bash
cp .env.example .env
# edit .env and set DASHBOARD_PASSWORD
docker compose up --build -d
```

The desk is on port 8741. The processes that share `./data` are the runner,
researcher, reviewer, wallet scout, evolver, and dashboard.

Without Docker, and without systemd:

```bash
cp .env.example .env
# edit .env and set DASHBOARD_PASSWORD
chmod +x scripts/start.sh scripts/stop.sh
./scripts/start.sh
```

`scripts/start.sh` creates `.venv` if needed, installs this package and
`supervisor`, and runs `supervisord -n -c supervisord.conf`. Stop it with
`./scripts/stop.sh`. Process logs are `data/runner.log`, `data/researcher.log`,
`data/reviewer.log`, and `data/dashboard.log`.

Run the pieces by hand:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]" && pip install supervisor
export DASHBOARD_PASSWORD='choose-one'
export LIVE_TRADING_ENABLED=false
export DATA_DIR="$PWD/data"
pytest
python -m btc_paper
python -m btc_paper.roles.researcher
python -m btc_paper.roles.reviewer
python -m btc_paper.dashboard
```

Open `http://<host>:8741` and enter `DASHBOARD_PASSWORD`. Leave the port
firewalled until that password is set. An empty password makes the dashboard
return 503 instead of serving the book.

Replay stored books:

```bash
python -m btc_paper.backtest
python -m btc_paper.backtest --strategy reversal_scalp
```

To retire a strategy without deleting its history:

```bash
sqlite3 data/paper.sqlite "UPDATE strategy_registry SET status='retired' WHERE name='pair_arb';"
```

Restart the runner after that. Retired rows are not switched back to paper
on the next start. Versions are appended to `strategy_versions`.

The owner's reversal band can be changed in `.env` (`REVERSAL_*`) or in
`data/strategy_params.json` under the key `reversal_scalp`. The JSON file wins.

## Strategies

Each one has its own fills, P&L, and the text reason stored on the order.
The approver logs a separate yes/no against the stake, daily-loss, and
losing-day limits. The reviewer ranks them and will not call a sample of
fewer than 15 settled markets anything but insufficient. It suggests
retirement only when there are at least 30 and the mean-P&L interval is
entirely below zero. It does not retire them itself.

| Name | Thesis |
| --- | --- |
| `reversal_scalp` | After a move that is large versus recent volatility in the first two minutes, buy the side offered at 5–10 cents and sell it into the bid at a take-profit (default 20 cents, or 2× entry) or in the last 25 seconds. This is the owner's discretionary rule. Thresholds are configurable. |
| `fair_value` | A zero-drift model from spot, the published price to beat, time left, and short-term volatility. Buy when that probability beats the ask by 4 cents after the taker fee, and hold to resolution. The spot feed is not Chainlink, so the hurdle is there on purpose. |
| `fair_value_floor30` | Fair value, but no ask under 30 cents. |
| `fair_value_sides` | Fair value, only 15-minute Down and 5-minute Up. |
| `fair_value_no_chase` | Fair value, skipping a side spot has already moved more than 5bp against. |
| `optimal2-15m-down` | Fair value's buy, restricted to the settled winner: 15-minute Down, ask 30–60 cents, spot within 15bp of the strike. |
| `optimal2-near-strike` | The two largest fair-value cells. 15-minute Down when spot is above the strike by less than 5bp, or 5-minute Up when spot is below it by less than 5bp. Ask 30–60 cents. |
| `optimal2-15m-maker-down` | Maker quote's back-of-queue bid, 15-minute Down only, bid 30–60 cents. That side won about 65% of the settled maker fills. |
| `fair_value_optimized` | The same model. It skips the slices that have been losing: asks under 30 cents, an edge of 10 cents or more, 5-minute Down, and the last minute of a 5-minute window. The runner rebuilds those gates every minute from settled fair-value trades. A gate moves only after eight settled trades. |
| `fair_value_last_call` | The same 4-cent fair-value buy, only in the last 2 minutes of a 5-minute market or the last 5 minutes of a 15-minute market. It still skips the final 20 seconds. The idea is late momentum's: a lead has less time to reverse once the window is about to close. It holds to resolution and does not change `fair_value`. |
| `moonshot` | Last third of a 5-minute or 15-minute market. Buy a side priced from 4¢ up to, but not including, 25¢, and only when the model still gives that side at least a 4% chance to finish in the money. The grade sets the stake: A $10, B $8, C $6.50, D $5. After the bid doubles the entry quote, a stop rests at the price that returns the cost and both taker fees. It sells only if the bid falls back to that stop. |
| `late_momentum` | In the last 20–75 seconds, a lead of about 1.25 standard deviations is hard for the ending 60-second TWAP to give back. Buy the leader if the ask is still under 85 cents. |
| `fair_value_15m`, `fair_value_5m`, `fair_value_book`, `fair_value_mid` | Variations of fair value. 15-minute only, 5-minute with a 6-cent edge, an ask with at least $25 resting, and the middle of the window. The original fair value model is unchanged. |
| `late_momentum_15m`, `late_momentum_wide` | Late momentum on 15-minute markets only, and a wider clock (20–120 seconds, a 1.0 sigma lead, ask under 80 cents). |
| `maker_quote_15m`, `pair_arb_15m` | The 15-minute slice of maker quote and pair arb. The 5-minute maker book has lost money. |
| `cross_window` | The 5-minute book reprices faster than the 15-minute book on the same move. Buy the 15-minute side when the 5-minute mid is at least 8 cents through its ask and spot agrees. |
| `pair_arb` | Buy Up and Down on the same snapshot when both asks plus taker fees cost under 99 cents. The pair pays $1. A missed second leg is a directional leftover, and the fill log shows it. |
| `maker_quote` | Rest a bid at the touch when fair value is at least 2 cents higher, at the back of the queue. Fill only if the best bid trades strictly through that price. Makers pay no fee; that part is verified. A rebate is not credited: `rebateRate` on the market is the pool fraction, and the account's maker tier is not something this process can see. |
| `gazi_posted` | The paid post's rule: 5-minute markets, about two minutes left, 5 cents of edge after fees, never above 70 cents, $15. |
| `gazi_wallet` | The linked wallet's shape: a cheap leg early, the other side only if the all-in pair stays under 97 cents. |
| `do_nothing` | Control. Its P&L stays at zero. |

## Roles

- **Researcher** (`python -m btc_paper.roles.researcher`) reads the last hour of snapshots every 10 minutes, and only when a trade has settled since its last pass. It writes spread and cheap-side counts and counts how many signals each strategy would have raised. It does not send those signals to the executor. There is no model call.
- **Runner** collects public books every second, fills due paper orders, and settles winners. It re-decides a flat market every 45 seconds, or sooner when a side moves 2 cents or spot moves $50. A market it already holds is re-decided every 5 seconds, or on a 1-cent move. Strategy reload and the fair-value gate retune run every 3 minutes.
- **Setup grader** runs on every proposed buy before an order exists. A is the best setup and may be up to 50% more shares than the strategy asked for, and only as much of that increase as the slice's win rate supports. B keeps the original size. C is 12.5% smaller. D is 25% smaller. Whole shares round down, and the $25 stake cap still applies.
- **Trade review** can veto that graded buy before the executor stores it. A veto fires when eight or more similar settled trades lost money, or when the resized order is under the 5-share minimum. One vetoed leg stops the rest of that buy. Sells are not graded and are not vetoed. Grades are stored in `setup_grades`, and a veto is also an `approvals` row.
- **Approver** is a module the runner calls after that review, before a paper order is stored. Every decision is a row in `approvals`.
- **Reviewer** (`python -m btc_paper.roles.reviewer`) writes a scorecard every 10 minutes, and only after a new settlement.
- **Wallet scout** (`python -m btc_paper.roles.wallet_tracker`) reads public Bitcoin 5-minute and 15-minute wallets every 15 minutes and writes what their recent closes look like. It does not turn a strategy on and does not send orders. A daily cap stops a restart loop from polling all night.
- **Evolver** (`python -m btc_paper.roles.evolver`) runs every 15 minutes, and only when a trade has settled since the last pass. It replays the queue on our own books and turns a rule on only when the earlier markets and the later markets are both ahead after taker fees, with at least two later fills. A band that was found by scanning the full sample is taken off paper. The runner picks up a change within 3 minutes. A paper rule is paused when its expectancy per settled market is negative after 100 markets. Nothing is sized up before 150 settled markets with a positive expectancy on the full sample and on the most recent 50. A rule is proven only at 300 settled markets with both halves positive. The evolver does not send orders and does not call a model.

Phase 1 of a Polymarket BTC up/down desk. It watches the live 5-minute and
15-minute markets, stores the book and a public BTC print, and paper-trades.
It does not place orders and it does not need a private key.

## What it does

- Finds the current BTC 5m and 15m windows from the public Gamma API.
  Slugs are `btc-updown-5m-<unix>` and `btc-updown-15m-<unix>`. The windows themselves are aligned to UTC. The desk clock, fill times, and the daily P&L day are America/Phoenix (MST, no daylight saving). Market titles still use the exchange's own ET wording.
- Reads both outcome books from the CLOB REST API and the public market
  websocket (`wss://ws-subscriptions-clob.polymarket.com/ws/market`).
- Stores top-of-book snapshots, Gamma's price to beat and final price, and
  resolutions in SQLite.
- Paper-trades as a taker: the fill is the next snapshot after a latency,
  walking the asks, refusing size that is not there, and charging the fee.
- Replays those snapshots with `python -m btc_paper.backtest`.
- Serves a desk on port 8741.

## The account, and why there are two strategies

The handle is [@gaziozmn1](https://x.com/gaziozmn1) (Gazi), not `@gaxiozmn1`.
The Grok Bot post is marked as a paid partnership. It says a 5-minute BTC bot
waits until about two minutes are left, buys a side only when it is 5 cents
cheap after fees, never pays above 70 cents, stakes $15, skips most windows,
made $10,774 in 23 days, and lost $31 on its worst day. It links
`polymarket.com/@viniangus`.

That profile resolves to **viniangusso**, proxy
`0x03b4c58b1bb31007cb97e2c8f2216d33c805d29c`. Public Data API v2 on
1 Dec 2026:

| Claim in the post | Wallet |
| --- | --- |
| +$10,774 in 23 days | +$23,042 realized since 5 Oct 2026, after $7,285 of fees. Last 23 days were about +$8,300. |
| Worst day −$31 | Worst day about −$1,359. |
| 6,692 trades | 6,080 position rows, 26,220 fills. |
| Enter with ~2 minutes left | Of 300 recent entries, 193 were in the first 90 seconds of the window. |
| Never pay above 70¢ | Recent averages run from under 20¢ through the 80s. |
| One cheap side | 85 of those markets held both Up and Down. Median pair price about 98¢. |

The wallet is a real, profitable 5-minute BTC account. The post's rules are
not what the recent fills do. Rebates on the account are about $1,158, so
unlike some larger bots this one is not mostly a rebate story. Trading P&L
after fees is the bulk of the result. A recent 400-position slice was about
flat to slightly down, so the life-to-date number is not a promise about
next week.

The desk runs both, on paper:

- **Posted rules** (`gazi_posted`). 5-minute markets only, between 90 and 150
  seconds left. Buy the side whose model probability beats the ask by at least
  5 cents after the taker fee. Never pay above 70 cents. One clip of $15.
  Hold to the resolution. This is the post.
- **Wallet pairs** (`gazi_wallet`). In the first 20–100 seconds, buy 10 shares
  of a side offered at 49 cents or less. Later, buy the other side only when
  the all-in average (price plus taker fee) of the pair is 97 cents or less.
  Cap 50 shares a side. Until the second leg exists, the position is just a
  directional bet and can lose. This is the shape of the linked wallet, not a
  copy of its orders.
- **Do nothing.** A zero line, so a quiet market is not mistaken for an edge.

The probability model used by the posted rule is a zero-drift normal on the
distance between an exchange proxy and Gamma's price to beat. It is a filter,
not a claim that the model is right.

## Fees, settlement, and who can trade

Live market objects on 1 Dec 2026 had `feeSchedule.rate = 0.05`, exponent 1,
`takerOnly: true`, and `feeType: crypto_btc_5m_15m_fees`. That matches
[Polymarket's fee page](https://docs.polymarket.com/trading/fees):

```
fee = shares × 0.05 × price × (1 − price)
```

At 50 cents, 100 shares cost $1.25. The CLOB field `base_fee: 1000` was the
same on these tokens and on other fee tiers; it means fees are enabled, not
that the rate is 10%. Makers pay zero. This simulator is a taker and does
**not** credit maker or taker rebates. Older writeups that use a 0.07 crypto
rate are behind the current schedule.

Both the 5-minute and the 15-minute BTC markets currently resolve on
Chainlink's BTC/USD **60-second TWAP**
(`https://data.chain.link/streams/btc-usd-twap-60s-streams`). Up wins when the
ending TWAP is greater than or equal to the starting TWAP. Gamma publishes
those two numbers as `eventMetadata.priceToBeat` and `finalPrice`. The public
RTDS price topics now return HTTP 400 and point at PolyBolt, which requires
CLOB credentials and a Chainlink API key. This desk does not have those, so
the path *during* the window is a Coinbase (or Kraken) print and a 60-second
average of that print. That is not the settlement price. Binance's public
REST API returned HTTP 451 from this machine.

The event payload is marked `restricted: true`. Polymarket International
prohibits US persons. Polymarket US is a different exchange with a different
fee schedule. Phase 1 only reads public data. It does not bypass a geo block,
and the live module will not grow one.

A $15 taker fits the touch we saw (often a cent wide, a few hundred shares).
The post's "$170 on a strong signal" would walk that book. Minimum size on
these markets was 5 shares.

## Run it

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest

# terminal 1 — collector and paper loop
python -m btc_paper

# terminal 2 — desk
python -m btc_paper.dashboard
```

Open [http://127.0.0.1:8741](http://127.0.0.1:8741).

Or, from the repo root:

```bash
docker compose up --build
```

The desk is published on port 8741. SQLite lives in `./data/paper.sqlite`.
Snapshots are kept for 14 days (`SNAPSHOT_RETENTION_HOURS`). Copy `.env.example`
to `.env` if you want to change ports, stake, or latency. Leave
`LIVE_TRADING_ENABLED` false.

Replay what has been recorded:

```bash
python -m btc_paper.backtest
python -m btc_paper.backtest --strategy gazi_wallet
```

Backtests write a separate `run_id` (`backtest-...`) into the same database.
The desk shows the live run.

## Add a strategy

1. Add a class in `src/btc_paper/strategies.py` with `name`, `label`,
   `repeatable`, and `decide(view) -> list[Intent]`.
2. `decide` may only use the `MarketView`. No network, no clock of its own.
3. Register it in `build_strategies`.
4. Cover the rule with a test that builds a `MarketView` by hand.

`repeatable = False` means one attempt per market. The wallet strategy is
repeatable because it legs into a pair; it keeps its own cooldown.

## Live trading is not implemented

`src/btc_paper/live.py` raises before any client is constructed. Setting
`LIVE_TRADING_ENABLED=true` still raises `NotImplementedError`. A later phase
would use `polymarket-client` (`AsyncSecureClient`) or `py-clob-client-v2`,
with `POLYMARKET_PRIVATE_KEY`, `POLYMARKET_FUNDER`, and
`POLYMARKET_SIGNATURE_TYPE` supplied in the environment. A Chainlink key is
only needed for the official TWAP stream. None of those belong in the repo.

A single paper order still cannot stake more than `MAX_STAKE_USDC` (default
$25), and `KILL_SWITCH` still rejects every order. The running account P&L
does not stop trading. `MAX_DAILY_LOSS_USDC` and the three-losing-day pause
are not applied. None of this enables live orders.

## What the simulation leaves out

- Fills use the next stored book after the latency, not a queue. With
  one-second snapshots, a 250 ms latency still fills on the following
  snapshot, about a second later. If that book has moved through the limit,
  the order is rejected.
- There is no queue position, no partial cancel inside the second, and no
  extra impact beyond the recorded size. Stored depth is the top 8 levels.
- Taker fees are charged. Rebates are not. A maker who rests below the ask
  pays nothing and can earn a rebate; this desk does not pretend to be that
  maker. Copying a maker account as a taker is a different, usually worse, trade.
- The posted-rule model uses an exchange print against a Chainlink open.
  A few tens of dollars of basis is normal and will invent or hide the
  "only $10 from the open" situation the post describes.
- A pair that never gets its second leg is a directional position. The
  wallet's losing days are real. A green backtest on a few hours is noise.
  The Sharpe figure on the desk is daily P&L over its standard deviation,
  annualized, and it stays blank until there are two different days.
- Nothing here is a recommendation to trade. The point of the desk is to
  watch, in public data, whether either rule still has anything left after
  the spread and the fee.
