"""Wallet scout. Reads public Polymarket wallets and suggests paper rules.

It does not trade and it does not place orders. A suggestion is "proven" only
when the same rule, replayed on our own recorded books, is still ahead after
taker fees on at least 30 settled markets. Fewer markets are reported as a
sample, not as proof.
"""

from __future__ import annotations

import json
import logging
import statistics
import time
import urllib.parse
import urllib.request
from collections import defaultdict

from btc_paper.config import Settings
from btc_paper.db import Database
from btc_paper.fees import taker_fee
from decimal import Decimal

log = logging.getLogger("btc_paper.wallet_tracker")

DATA_API = "https://data-api.polymarket.com"
# Public profile cited by the Gazi post. Checked against Data API v2.
SEED_WALLETS = (
    "0x03b4c58b1bb31007cb97e2c8f2216d33c805d29c",
)
PROVEN_MARKETS = 300


def window_minutes(title: str) -> int | None:
    """Minutes between the two clock times in a market title. 5 or 15 is what we trade."""
    import re

    match = re.search(r"(\d{1,2}):(\d{2})(AM|PM)-(\d{1,2}):(\d{2})(AM|PM)", title or "")
    if not match:
        return None

    def minutes(hour: str, minute: str, meridiem: str) -> int:
        value = int(hour) % 12
        if meridiem == "PM":
            value += 12
        return value * 60 + int(minute)

    start = minutes(match.group(1), match.group(2), match.group(3))
    end = minutes(match.group(4), match.group(5), match.group(6))
    return (end - start) % (24 * 60)


def classify_positions(positions: list[dict]) -> dict:
    """Split recent Bitcoin 5m and 15m closes into pairs and one-sided bets."""
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in positions:
        title = row.get("title") or ""
        if "Bitcoin Up or Down" not in title:
            continue
        if window_minutes(title) not in (5, 15):
            continue
        grouped[title].append(row)
    pair_costs: list[float] = []
    pair_pnl = 0.0
    one_pnl = 0.0
    one_sided = 0
    for legs in grouped.values():
        by_outcome = {}
        for leg in legs:
            by_outcome[leg.get("outcome")] = leg
        pnl = sum(float(leg.get("realized_pnl") or 0) for leg in legs)
        if "Up" in by_outcome and "Down" in by_outcome:
            pair_costs.append(float(by_outcome["Up"]["avg_price"]) + float(by_outcome["Down"]["avg_price"]))
            pair_pnl += pnl
        else:
            one_sided += 1
            one_pnl += pnl
    return {
        "btc_markets": len(grouped),
        "pair_markets": len(pair_costs),
        "median_pair_cost": statistics.median(pair_costs) if pair_costs else None,
        "one_sided": one_sided,
        "pair_pnl": pair_pnl,
        "one_sided_pnl": one_pnl,
    }


def suggestion_for(report: dict, book_replay: dict | None) -> str:
    """Tell the team what the wallet sample supports, and whether our books agree."""
    parts = []
    markets = int(report.get("btc_markets") or 0)
    if markets == 0:
        return "No recent Bitcoin 5-minute or 15-minute closes in the sample."
    pair_pnl = float(report.get("pair_pnl") or 0)
    one_pnl = float(report.get("one_sided_pnl") or 0)
    median = report.get("median_pair_cost")
    if report.get("pair_markets"):
        parts.append(
            f"Pairs: {report['pair_markets']} markets, median Up+Down price {median:.3f}, "
            f"realized {pair_pnl:.0f}."
        )
    if report.get("one_sided"):
        parts.append(f"One-sided bets: {report['one_sided']} markets, realized {one_pnl:.0f}.")
    if median is not None and median < 1 and pair_pnl > one_pnl:
        parts.append("The sample makes more from pairs bought under $1 than from picking a side.")
    elif one_pnl > pair_pnl and one_pnl > 0:
        parts.append("The sample makes more from one-sided bets than from pairs.")
    else:
        parts.append("Neither pairs nor one-sided bets are clearly ahead in this page of closes.")
    if book_replay is None:
        parts.append("Not replayed on our books.")
    else:
        parts.append(book_replay["verdict"])
    return " ".join(parts)


def _get(url: str) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "btc-paper/0.1"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def recent_btc_wallets(limit_trades: int = 500) -> list[str]:
    """Wallets that just traded a Bitcoin 5-minute or 15-minute market.

    The global leaderboard is mostly other markets. Recent trades are the
    people actually in the books we record.
    """
    payload = _get(f"{DATA_API}/v2/trades?limit={limit_trades}")
    counts: dict[str, int] = defaultdict(int)
    for row in payload.get("data") or []:
        title = row.get("title") or ""
        if "Bitcoin Up or Down" not in title or window_minutes(title) not in (5, 15):
            continue
        wallet = row.get("proxy_wallet") or ""
        if wallet:
            counts[wallet] += 1
    return sorted(counts, key=counts.get, reverse=True)[:10]


def account_stats(address: str) -> dict:
    payload = _get(f"{DATA_API}/v2/user-stats?user={address}")
    data = payload.get("data") or {}
    pnl = data.get("all_time_pnl") or {}
    return {
        "name": None,
        "realized_pnl": pnl.get("realized_pnl"),
        "fees": pnl.get("fees"),
    }


def recent_positions(address: str, limit: int = 100) -> list[dict]:
    query = urllib.parse.urlencode({
        "user": address,
        "status": "CLOSED",
        "limit": str(limit),
        "sortBy": "TIMESTAMP",
        "sortDirection": "DESC",
    })
    payload = _get(f"{DATA_API}/v2/positions?{query}")
    return payload.get("data") or []


def replay_pair(db: Database) -> dict:
    """Buy five shares of each side the first time both asks plus fees cost under $1.

    One attempt per resolved market. This is the pair behavior the wallet
    sample describes, checked against our own asks.
    """
    markets = {
        row["condition_id"]: dict(row)
        for row in db.conn.execute("SELECT * FROM markets WHERE winner IS NOT NULL")
    }
    trades = 0
    pnl = Decimal("0")
    for condition, market in markets.items():
        snaps = db.conn.execute(
            "SELECT book_json FROM snapshots WHERE condition_id=? ORDER BY ts_ms",
            (condition,),
        ).fetchall()
        rate = Decimal(market.get("fee_rate") or "0.05")
        filled = False
        for snap in snaps:
            if not snap["book_json"]:
                continue
            book = json.loads(snap["book_json"])
            up_asks = book.get("up", {}).get("asks") or []
            down_asks = book.get("down", {}).get("asks") or []
            if not up_asks or not down_asks:
                continue
            up_ask, up_size = Decimal(str(up_asks[0][0])), Decimal(str(up_asks[0][1]))
            down_ask, down_size = Decimal(str(down_asks[0][0])), Decimal(str(down_asks[0][1]))
            shares = min(Decimal("5"), up_size, down_size)
            if shares < 5:
                continue
            fee = taker_fee(shares, up_ask, rate, Decimal("1")) + taker_fee(shares, down_ask, rate, Decimal("1"))
            cost = shares * (up_ask + down_ask) + fee
            if cost >= shares:
                continue
            # One side pays $1 per share. The other pays nothing.
            pnl += shares - cost
            trades += 1
            filled = True
            break
        if not filled:
            continue
    proven = trades >= PROVEN_MARKETS and pnl > 0
    if trades == 0:
        verdict = "Pair replay found no sub-dollar pair on our resolved books."
    else:
        verdict = (
            f"Pair replay on our books: {trades} markets, P&L {pnl:.2f} after taker fees. "
            + ("Proven on that bar." if proven else f"Not proven. The bar is {PROVEN_MARKETS} winning markets.")
        )
    return {"trades": trades, "pnl": float(pnl), "proven": proven, "verdict": verdict}


def replay_leader_hold(db: Database) -> dict:
    """Buy the side spot is already on, at 55-80 cents, with 40-150s left. Hold to the winner.

    Uses only our stored books. This is the check against copying a wallet story
    that our own asks cannot fill.
    """
    markets = {
        row["condition_id"]: dict(row)
        for row in db.conn.execute("SELECT * FROM markets WHERE winner IS NOT NULL")
    }
    trades = 0
    pnl = Decimal("0")
    for condition, market in markets.items():
        snaps = db.conn.execute(
            "SELECT * FROM snapshots WHERE condition_id=? ORDER BY ts_ms", (condition,)
        ).fetchall()
        beat = market.get("price_to_beat")
        end_ts = market.get("end_ts")
        if not beat or not end_ts:
            continue
        beat = Decimal(beat)
        filled = None
        for snap in snaps:
            tte = int(end_ts) - int(snap["ts_ms"]) / 1000
            if not (40 <= tte <= 150) or not snap["spot"] or not snap["book_json"]:
                continue
            spot = Decimal(snap["spot"])
            book = json.loads(snap["book_json"])
            side = "up" if spot >= beat else "down"
            asks = book.get(side, {}).get("asks") or []
            if not asks:
                continue
            ask = Decimal(str(asks[0][0]))
            size = Decimal(str(asks[0][1]))
            if ask < Decimal("0.55") or ask > Decimal("0.80") or size < 5:
                continue
            shares = min(Decimal("10"), size)
            fee = taker_fee(shares, ask, Decimal(market.get("fee_rate") or "0.05"), Decimal("1"))
            filled = (side, shares, ask * shares + fee)
            break
        if filled is None:
            continue
        side, shares, cost = filled
        won = (side == "up" and market["winner"] == "Up") or (side == "down" and market["winner"] == "Down")
        pnl += (shares if won else Decimal("0")) - cost
        trades += 1
    proven = trades >= PROVEN_MARKETS and pnl > 0
    if trades == 0:
        verdict = "Leader-hold replay found no fill on our resolved books."
    else:
        verdict = (
            f"Leader-hold replay on our books: {trades} markets, P&L {pnl:.2f} after taker fees. "
            + ("Proven on that bar." if proven else f"Not proven. The bar is {PROVEN_MARKETS} winning markets.")
        )
    return {"trades": trades, "pnl": float(pnl), "proven": proven, "verdict": verdict}


def scan_once(db: Database, leaderboard_limit: int = 20) -> list[str]:
    now = int(time.time() * 1000)
    leader = replay_leader_hold(db)
    pair = replay_pair(db)
    notes = [leader["verdict"], pair["verdict"]]
    addresses = [(addr, "viniangusso" if addr == SEED_WALLETS[0] else "") for addr in SEED_WALLETS]
    try:
        for address in recent_btc_wallets():
            if address.lower() not in {item[0].lower() for item in addresses}:
                addresses.append((address, ""))
    except Exception as exc:
        notes.append(f"Recent-trade read failed: {exc}")
    books = {"verdict": leader["verdict"] + " " + pair["verdict"]}
    kept = 0
    for address, name in addresses:
        try:
            stats = account_stats(address)
            positions = recent_positions(address)
        except Exception as exc:
            log.info("wallet %s failed: %s", address, exc)
            continue
        report = classify_positions(positions)
        if report["btc_markets"] < 5 and address not in SEED_WALLETS:
            continue
        text = suggestion_for(report, books if address in SEED_WALLETS else None)
        if stats["realized_pnl"] is not None:
            text = f"All-time realized {float(stats['realized_pnl']):.0f} after fees. Recent page: {text}"
        db.add_wallet_report({
            "ts_ms": now,
            "address": address,
            "name": name,
            "realized_pnl": None if stats["realized_pnl"] is None else str(stats["realized_pnl"]),
            "fees": None if stats["fees"] is None else str(stats["fees"]),
            "btc_markets": report["btc_markets"],
            "pair_markets": report["pair_markets"],
            "median_pair_cost": None if report["median_pair_cost"] is None else f"{report['median_pair_cost']:.4f}",
            "one_sided": report["one_sided"],
            "one_sided_pnl": f"{report['one_sided_pnl']:.2f}",
            "pair_pnl": f"{report['pair_pnl']:.2f}",
            "suggestion": text,
        })
        label = name or address[:10]
        notes.append(f"{label}: {text}")
        kept += 1
        if kept >= 8:
            break
    if kept == 0:
        notes.append("No wallet in this pass had five or more recent Bitcoin 5m or 15m closes.")
    return notes


def main() -> None:
    from btc_paper.clock import configure_logging
    configure_logging()
    settings = Settings.from_env()
    db = Database(settings.db_path)
    log.info("wallet tracker writing to %s", settings.db_path)
    while True:
        now_ms = int(time.time() * 1000)
        try:
            from btc_paper.cadence import budget_open, consume_budget

            if budget_open(db, "wallet", now_ms):
                for line in scan_once(db):
                    db.add_research(now_ms, "wallet", "Wallet scout", line)
                    log.info("%s", line)
                consume_budget(db, "wallet", now_ms)
        except Exception:
            log.exception("wallet scan failed")
        time.sleep(900)


if __name__ == "__main__":
    main()
