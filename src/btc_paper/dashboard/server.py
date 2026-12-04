"""Auto-refreshing desk. Reads SQLite. Places nothing."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.parse
from btc_paper.clock import mst_day, now_mst, window_mst
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from btc_paper.config import Settings
from btc_paper.db import Database
from btc_paper.live import live_trading_enabled
from btc_paper.metrics import combine_positions, summarize
from btc_paper.strategies import build_strategies

HTML = (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
COOKIE = "desk_session"

def _login_page(message: str = "") -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>BTC paper desk</title>
<style>
body{{margin:0;background:#12160f;color:#f3ecd8;font:16px/1.4 Georgia,serif;display:grid;place-items:center;min-height:100vh}}
form{{width:min(420px,92vw);background:#1c2418;border:1px solid #31402c;border-radius:12px;padding:22px}}
h1{{font-weight:500;font-size:26px;margin:0 0 8px}}
p{{color:#9aa58f;margin:0 0 16px}}
input{{width:100%;padding:10px;border-radius:8px;border:1px solid #31402c;background:#12160f;color:#f3ecd8;font:15px ui-monospace,monospace}}
button{{margin-top:12px;background:#e3b15a;color:#12160f;border:0;border-radius:8px;padding:8px 14px;font:15px Georgia,serif;cursor:pointer}}
.err{{color:#e38972;min-height:1.2em}}
</style></head><body><form method="post" action="/login">
<h1>BTC paper desk</h1>
<p>Paper only. Enter the dashboard password.</p>
<p class="err">{message}</p>
<input type="password" name="password" autocomplete="current-password" required>
<button type="submit">Open the desk</button>
</form>
<script>
const saved = sessionStorage.getItem("desk");
if (saved) location.replace("/?t=" + encodeURIComponent(saved));
</script>
</body></html>"""


def _seal(password: str) -> str:
    return hmac.new(password.encode(), b"btc-paper-desk-v2", hashlib.sha256).hexdigest()


async def _posted_password(request: Request) -> str:
    """Read the password from a browser form or a JSON body."""
    body = await request.body()
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        try:
            payload = json.loads(body.decode() or "{}")
        except json.JSONDecodeError:
            return ""
        return str(payload.get("password") or "")
    parsed = urllib.parse.parse_qs(body.decode(errors="replace"), keep_blank_values=True)
    values = parsed.get("password") or [""]
    return values[0]


def _match(candidate: str, seal: str) -> bool:
    if len(candidate) != len(seal):
        return False
    return hmac.compare_digest(candidate, seal)


def _authed(request: Request, password: str) -> bool:
    """Cookie, header, or ?t= all count. The port proxy drops Set-Cookie on redirects."""
    if not password:
        return False
    seal = _seal(password)
    presented = (
        request.cookies.get(COOKIE, ""),
        request.headers.get("x-desk-token", ""),
        request.query_params.get("t", ""),
    )
    return any(_match(item, seal) for item in presented)


def _app_html(token: str) -> str:
    return HTML.replace(
        "</head>",
        f'<meta name="desk-token" content="{token}"></head>',
        1,
    )


def _d(value: object) -> str:
    if value is None or value == "":
        return ""
    return format(Decimal(str(value)), "f")


def _age(updated_ms: int | None, now_ms: int) -> float | None:
    if not updated_ms:
        return None
    return round((now_ms - int(updated_ms)) / 1000, 1)


def _retired_index(database: Database) -> dict[str, dict]:
    """Name, label, and the note written when the model was taken off paper."""
    labels = {strategy.name: getattr(strategy, "label", strategy.name) for strategy in build_strategies()}
    notes: dict[str, dict] = {}
    for row in database.conn.execute(
        "SELECT name, note, created_ms FROM strategy_versions WHERE status='retired' ORDER BY id"
    ):
        notes[row["name"]] = {"note": (row["note"] or "").strip(), "ts_ms": row["created_ms"]}
    found: dict[str, dict] = {}
    for row in database.strategies():
        if row["status"] != "retired":
            continue
        note = notes.get(row["name"], {})
        found[row["name"]] = {
            "label": labels.get(row["name"], row["name"]),
            "reason": note.get("note") or "Retired. No note was stored.",
            "retired_ms": note.get("ts_ms"),
        }
    return found


def build_payload(db: Database, run_id: str) -> dict:
    now_ms = int(time.time() * 1000)
    now_s = now_ms / 1000
    today = mst_day()
    retired = _retired_index(db)
    strategies = [item for item in build_strategies() if item.name not in retired]
    positions = [row for row in db.positions(run_id) if row["strategy"] not in retired]
    results = combine_positions(positions)
    latest = {row["condition_id"]: row for row in db.latest_snapshots()}
    markets = []
    for row in db.conn.execute(
        "SELECT * FROM markets WHERE start_ts <= ? AND end_ts >= ? ORDER BY duration",
        (now_s + 5, now_s - 5),
    ):
        snap = latest.get(row["condition_id"], {})
        beat = row["price_to_beat"]
        spot = snap.get("spot")
        basis = None
        if beat and spot:
            basis = format(Decimal(spot) - Decimal(beat), "f")
        markets.append({
            "duration": row["duration"],
            "title": row["title"],
            "slug": row["slug"],
            "tte": None if not row["end_ts"] else round(row["end_ts"] - now_s, 1),
            "price_to_beat": beat,
            "final_price": row["final_price"],
            "winner": row["winner"],
            "spot": spot,
            "spot_twap": snap.get("spot_twap"),
            "spot_source": snap.get("spot_source"),
            "basis": basis,
            "up_bid": snap.get("up_bid"),
            "up_ask": snap.get("up_ask"),
            "up_ask_sz": snap.get("up_ask_sz"),
            "down_bid": snap.get("down_bid"),
            "down_ask": snap.get("down_ask"),
            "down_ask_sz": snap.get("down_ask_sz"),
            "book_age_s": _age(snap.get("ts_ms"), now_ms),
            "resolution_source": row["resolution_source"],
            "fee_rate": row["fee_rate"],
            "lookback": row["lookback_seconds"],
        })
    groups = []
    for strategy in strategies:
        for duration in ("5m", "15m", "all"):
            chosen = [
                item for item in results
                if item.strategy == strategy.name and (duration == "all" or item.duration == duration)
            ]
            summary = summarize(chosen, today)
            groups.append({
                "strategy": strategy.name,
                "label": strategy.label,
                "blurb": strategy.blurb,
                "duration": duration,
                "trades": summary.trades,
                "wins": summary.wins,
                "win_rate": summary.win_rate,
                "total_pnl": format(summary.total_pnl, "f"),
                "today_pnl": format(summary.today_pnl, "f"),
                "fees": format(summary.fees, "f"),
                "avg_edge": None if summary.avg_edge is None else format(summary.avg_edge, "f"),
                "max_drawdown": format(summary.max_drawdown, "f"),
                "sharpe": summary.sharpe,
                "sharpe_note": summary.sharpe_note,
                "curve": summary.curve,
            })
    open_rows = []
    for row in db.open_positions(run_id):
        if row["strategy"] in retired:
            continue
        snap = latest.get(row["condition_id"], {})
        bid = snap.get("up_bid") if row["outcome"] == "Up" else snap.get("down_bid")
        mark = None
        if bid:
            mark = format(Decimal(row["size"]) * Decimal(bid) - Decimal(row["notional"]) - Decimal(row["fees"]), "f")
        open_rows.append({
            "strategy": row["strategy"],
            "duration": row["duration"],
            "title": row["title"],
            "outcome": row["outcome"],
            "size": row["size"],
            "avg_price": row["avg_price"],
            "fees": row["fees"],
            "reason": row["reason"],
            "mark": mark,
        })
    health = []
    for row in db.health():
        health.append({
            "component": row["component"],
            "status": row["status"],
            "detail": row["detail"],
            "age_s": _age(row["updated_ms"], now_ms),
        })
    return {
        "now": now_mst().isoformat(timespec="seconds"),
        "run_id": run_id,
        "runs": db.run_ids(),
        "live_trading": live_trading_enabled(),
        "orders_sent": False,
        "snapshots_per_minute": db.snapshot_count_since(now_ms - 60_000),
        "risk": {
            "enabled": Settings.from_env().risk_limits_enabled,
            "kill_switch": Settings.from_env().kill_switch,
            "max_stake": str(Settings.from_env().max_stake_usdc),
            "max_daily_loss": str(Settings.from_env().max_daily_loss_usdc),
        },
        "health": health,
        "markets": markets,
        "groups": groups,
        "open_positions": open_rows,
        "recent": [row for row in db.recent_fills(run_id, 40) if row["strategy"] not in retired][:24],
    }


def _market_bid(row: dict, snap: dict | None) -> Decimal | None:
    """Where the held side sits: the best bid, which is the price a sale would hit."""
    if not snap:
        return None
    bid = snap.get("up_bid") if row.get("outcome") == "Up" else snap.get("down_bid")
    if bid in (None, ""):
        other = snap.get("down_bid") if row.get("outcome") == "Up" else snap.get("up_bid")
        # A one-sided book at 95 cents or more means this side has no bid. It sits at zero.
        if other in (None, "") or Decimal(other) < Decimal("0.95"):
            return None
        return Decimal("0")
    return Decimal(bid)


def live_pnl_from_entry(size: Decimal, entry: Decimal, market: Decimal, fees: Decimal = Decimal("0")) -> Decimal:
    """(where the market sits − entry) × size, minus fees already paid."""
    return (size * (market - entry) - fees).quantize(Decimal("0.00001"))


def _leg_mark(row: dict, snap: dict | None) -> Decimal | None:
    market = _market_bid(row, snap)
    if market is None:
        return None
    size = Decimal(row["size"])
    if row.get("avg_price") not in (None, ""):
        entry = Decimal(row["avg_price"])
    elif size > 0:
        entry = Decimal(row["notional"]) / size
    else:
        return None
    fees = Decimal(row["fees"] or "0")
    return live_pnl_from_entry(size, entry, market, fees)


def _live_pnl(settled: Decimal, held: list[dict], books: dict[str, dict]) -> tuple[Decimal, list[tuple[dict, Decimal | None]], bool]:
    """Settled P&L plus open marks at the current bid. Unmarked legs are flagged."""
    total = settled
    marked: list[tuple[dict, Decimal | None]] = []
    unmarked = False
    for row in held:
        prior = Decimal(row.get("realized_pnl") or "0")
        mark = _leg_mark(row, books.get(row["condition_id"]))
        marked.append((row, mark))
        total += prior
        if mark is None:
            unmarked = True
        else:
            total += mark
    return total, marked, unmarked


def _leaderboard(database: Database, run_id: str) -> list[dict]:
    from btc_paper.metrics import combine_positions, mean_pnl_interval, summarize, wilson_interval
    from btc_paper.strategies import build_strategies

    today = mst_day()
    results = combine_positions(database.positions(run_id))
    latest_books = {row["condition_id"]: row for row in database.latest_snapshots()}
    meta = {row["name"]: row for row in database.strategies()}
    retired = _retired_index(database)
    catalog = build_strategies()
    opens: dict[str, list] = {}
    for row in database.open_positions(run_id):
        opens.setdefault(row["strategy"], []).append(row)
    last_order: dict[str, dict] = {}
    for row in database.conn.execute(
        """
        SELECT strategy, status, reason, decision_ms
        FROM orders WHERE run_id=? ORDER BY id DESC
        """,
        (run_id,),
    ):
        last_order.setdefault(row["strategy"], dict(row))
    rows = []
    seen = set()
    ordered = list(catalog) + [
        type("Extra", (), {"name": name, "label": name, "blurb": "", "version": "", "status": "paper"})()
        for name in meta
        if name not in {item.name for item in catalog}
    ]
    for strategy in ordered:
        name = strategy.name
        if name in seen:
            continue
        seen.add(name)
        chosen = [item for item in results if item.strategy == name]
        summary = summarize(chosen, today)
        info = meta.get(name, {})
        held = opens.get(name, [])
        live_pnl, live_open, unmarked = _live_pnl(summary.total_pnl, held, latest_books)
        if info.get("status") == "candidate":
            state = "candidate"
        elif info.get("status") == "retired":
            state = "retired"
        elif name == "do_nothing":
            state = "control"
        elif held:
            state = "in a trade"
        elif summary.trades:
            state = "has results"
        else:
            state = "watching"
        recent = last_order.get(name)
        rows.append({
            "strategy": name,
            "label": getattr(strategy, "label", name),
            "version": info.get("version") or getattr(strategy, "version", ""),
            "status": info.get("status", getattr(strategy, "status", "paper")),
            "thesis": (info.get("thesis") or getattr(strategy, "blurb", "") or "").strip(),
            "blurb": (getattr(strategy, "blurb", "") or "").strip(),
            "state": state,
            "trades": summary.trades,
            "wins": summary.wins,
            "win_rate": summary.win_rate,
            "win_ci": wilson_interval(summary.wins, summary.trades),
            "total_pnl": format(summary.total_pnl, "f"),
            "live_pnl": format(live_pnl, "f"),
            "live_unmarked": unmarked,
            "today_pnl": format(summary.today_pnl, "f"),
            "fees": format(summary.fees, "f"),
            "max_drawdown": format(summary.max_drawdown, "f"),
            "mean_ci": mean_pnl_interval([item.pnl for item in chosen]),
            "sharpe": summary.sharpe,
            "sharpe_note": summary.sharpe_note,
            "open_count": len(held),
            "open": [
                {
                    "outcome": row["outcome"],
                    "size": row["size"],
                    "avg_price": row["avg_price"],
                    "title": row["title"],
                    "duration": row["duration"],
                    "reason": row["reason"],
                    "mark": None if mark is None else format(mark, "f"),
                }
                for row, mark in live_open[:4]
            ],
            "last_order": None if recent is None else {
                "status": recent["status"],
                "reason": recent["reason"],
                "ts_ms": recent["decision_ms"],
            },
            "retired_reason": retired.get(name, {}).get("reason") or "",
            "retired_ms": retired.get(name, {}).get("retired_ms"),
        })
    return rows


def _open_trades(database: Database, run_id: str) -> list[dict]:
    """One row per open position: model, market, entry, and that position's live P&L."""
    from btc_paper.strategies import build_strategies

    retired = _retired_index(database)
    labels = {strategy.name: strategy.label for strategy in build_strategies()}
    books = {row["condition_id"]: row for row in database.latest_snapshots()}
    windows = {
        row["condition_id"]: row
        for row in database.conn.execute("SELECT condition_id, start_ts, end_ts FROM markets")
    }
    trades = []
    for row in database.open_positions(run_id):
        if row["strategy"] in retired:
            continue
        mark = _leg_mark(row, books.get(row["condition_id"]))
        if mark is not None:
            mark += Decimal(row.get("realized_pnl") or "0")
        window = windows.get(row["condition_id"])
        # A window that has already ended is not a live trade, even if the
        # result has not been written yet.
        if window and window["end_ts"] and int(window["end_ts"]) < time.time() - 20:
            continue
        if window and window["start_ts"] and window["end_ts"]:
            title = window_mst(window["start_ts"], window["end_ts"])
        else:
            title = row["title"] or ""
        trades.append({
            "strategy": row["strategy"],
            "condition_id": row["condition_id"],
            "label": labels.get(row["strategy"], row["strategy"]),
            "duration": row["duration"] or "",
            "title": title,
            "outcome": row["outcome"],
            "size": row["size"],
            "entry": row["avg_price"],
            "notional": row["notional"],
            "live_pnl": None if mark is None else format(mark, "f"),
        })
    trades.sort(key=lambda item: (item["duration"], item["label"], item["outcome"]))
    return trades


def _equity(database: Database, run_id: str) -> list[dict]:
    """Active-book P&L after each settled market, ending at the live mark.

    Retired models stay off this curve. Their results are only on the retired page.
    """
    retired = _retired_index(database)
    positions = [row for row in database.positions(run_id) if row["strategy"] not in retired]
    results = combine_positions(positions)
    points: list[dict] = []
    total = Decimal("0")
    if results:
        points.append({"t": results[0].settled_ms, "pnl": 0.0})
    for item in results:
        total += item.pnl
        points.append({"t": item.settled_ms, "pnl": float(total)})
    books = {row["condition_id"]: row for row in database.latest_snapshots()}
    live = Decimal("0")
    for row in database.open_positions(run_id):
        if row["strategy"] in retired:
            continue
        mark = _leg_mark(row, books.get(row["condition_id"]))
        if mark is None:
            continue
        live += mark + Decimal(row.get("realized_pnl") or "0")
    now_ms = int(time.time() * 1000)
    points.append({"t": now_ms, "pnl": float(total + live)})
    return points


def create_app(db: Database | None = None) -> FastAPI:
    settings = Settings.from_env()
    database = db or Database(settings.db_path)
    password = settings.dashboard_password
    app = FastAPI(title="BTC paper desk", docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def require_password(request: Request, call_next):
        if not password:
            return HTMLResponse(
                _login_page("Set DASHBOARD_PASSWORD before exposing this port."),
                status_code=503,
            )
        if request.url.path == "/login":
            response = await call_next(request)
        elif _authed(request, password):
            response = await call_next(request)
        elif request.url.path.startswith("/api/"):
            response = JSONResponse({"error": "login required"}, status_code=401)
        else:
            response = RedirectResponse("/login", status_code=303)
        # A cached /api/desk response is what makes the page look frozen
        # until a manual refresh.
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/login", response_class=HTMLResponse)
    def login_form() -> str:
        return _login_page()

    @app.post("/login")
    async def login_submit(request: Request):
        given = (await _posted_password(request)).strip()
        if given and hmac.compare_digest(
            hashlib.sha256(given.encode()).hexdigest(),
            hashlib.sha256(password.encode()).hexdigest(),
        ):
            # Return the desk directly. A 303 makes the port proxy follow the
            # redirect itself and drop the Set-Cookie, which looks like a bad password.
            token = _seal(password)
            response = HTMLResponse(_app_html(token))
            response.set_cookie(
                COOKIE,
                token,
                httponly=True,
                samesite="lax",
                path="/",
                max_age=60 * 60 * 24 * 14,
            )
            return response
        return HTMLResponse(_login_page("Wrong password."), status_code=401)

    @app.get("/", response_class=HTMLResponse)
    @app.get("/overview", response_class=HTMLResponse)
    @app.get("/dashboard", response_class=HTMLResponse)
    @app.get("/strategies", response_class=HTMLResponse)
    @app.get("/expectancy", response_class=HTMLResponse)
    @app.get("/timing", response_class=HTMLResponse)
    @app.get("/iterations", response_class=HTMLResponse)
    @app.get("/s/{name}", response_class=HTMLResponse)
    @app.get("/approvals", response_class=HTMLResponse)
    @app.get("/research", response_class=HTMLResponse)
    @app.get("/review", response_class=HTMLResponse)
    @app.get("/retired", response_class=HTMLResponse)
    def index(request: Request) -> str:
        token = request.query_params.get("t", "")
        if _match(token, _seal(password)):
            return _app_html(token)
        return HTML

    board_cache: dict = {"cursor": None, "run": None, "body": None}
    desk_cache: dict = {"cursor": None, "run": None, "body": None}
    rank_cache: dict = {"cursor": None, "run": None, "rows": None, "equity": None}

    def _cursor(run: str) -> str:
        from btc_paper.dashboard.board import settlement_cursor

        return settlement_cursor(database, run)

    def _ranked(run: str) -> list[dict]:
        cursor = _cursor(run)
        if rank_cache["cursor"] != cursor or rank_cache["run"] != run or rank_cache["rows"] is None:
            rank_cache["rows"] = _leaderboard(database, run)
            rank_cache["equity"] = _equity(database, run)
            rank_cache["cursor"] = cursor
            rank_cache["run"] = run
        return rank_cache["rows"]

    @app.get("/api/board")
    def board(run: str = "live") -> JSONResponse:
        """Rankings, expectancy, timing, and iterations. Rebuilt only after a settle."""
        from btc_paper.dashboard.board import build_board

        cursor = _cursor(run)
        if board_cache["cursor"] != cursor or board_cache["run"] != run or board_cache["body"] is None:
            body = build_board(database, run)
            body["cursor"] = cursor
            board_cache["cursor"] = cursor
            board_cache["run"] = run
            board_cache["body"] = body
        return JSONResponse(board_cache["body"])

    @app.get("/api/tick")
    def tick(run: str = "live") -> JSONResponse:
        """Spot, open marks, and the settlement watermark. This is the one-second call."""
        from btc_paper.dashboard.board import live_tick

        return JSONResponse(live_tick(database, run))

    @app.get("/api/desk")
    def desk(run: str = "live") -> JSONResponse:
        cursor = _cursor(run)
        if desk_cache["cursor"] != cursor or desk_cache["run"] != run or desk_cache["body"] is None:
            desk_cache["body"] = build_payload(database, run)
            desk_cache["cursor"] = cursor
            desk_cache["run"] = run
        return JSONResponse(desk_cache["body"])

    @app.get("/api/live")
    def live_marks(run: str = "live") -> JSONResponse:
        """Open marks only. Settled totals come from the cached rank, not a fresh scan."""
        from btc_paper.dashboard.board import live_tick

        fresh = live_tick(database, run)
        trading = {trade["strategy"] for trade in fresh["trades"]}
        models = []
        account = Decimal("0")
        for row in _ranked(run):
            if row["status"] == "retired":
                continue
            mark = Decimal(str(fresh["marks"].get(row["strategy"], "0")))
            live = Decimal(row["total_pnl"] or "0") + mark
            account += live
            if row["strategy"] in trading:
                models.append({"strategy": row["strategy"], "live_pnl": format(live, "f")})
        trades = []
        for trade in fresh["trades"]:
            copied = dict(trade)
            if copied["live_pnl"] is not None:
                copied["live_pnl"] = format(Decimal(str(copied["live_pnl"])), "f")
            trades.append(copied)
        return JSONResponse({
            "trades": trades,
            "models": models,
            "account": format(account, "f"),
        })

    @app.get("/api/leaderboard")
    def leaderboard(run: str = "live") -> JSONResponse:
        from btc_paper.dashboard.board import live_tick

        fresh = live_tick(database, run)
        rows = [row for row in _ranked(run) if row["status"] != "retired"]
        return JSONResponse({
            "rows": rows,
            "trades": fresh["trades"],
            "equity": rank_cache["equity"],
            "live_trading": False,
        })

    @app.get("/api/retired")
    def retired(run: str = "live") -> JSONResponse:
        rows = [row for row in _leaderboard(database, run) if row["status"] == "retired"]
        rows.sort(key=lambda row: row.get("retired_ms") or 0, reverse=True)
        return JSONResponse({"rows": rows})

    @app.get("/api/strategy/{name}")
    def strategy_page(name: str, run: str = "live") -> JSONResponse:
        meta = database.strategy(name)
        if meta is None:
            return JSONResponse({"error": "unknown strategy"}, status_code=404)
        fills = [row for row in database.recent_fills(run, 200) if row["strategy"] == name]
        positions = [row for row in database.positions(run) if row["strategy"] == name]
        return JSONResponse({
            "strategy": meta,
            "versions": database.versions(name),
            "fills": fills,
            "positions": positions[-40:],
            "approvals": database.approvals(40, name),
        })

    @app.get("/api/approvals")
    def approvals() -> JSONResponse:
        gone = _retired_index(database)
        rows = [row for row in database.approvals(160) if row["strategy"] not in gone][:100]
        return JSONResponse({"rows": rows})

    @app.get("/api/research")
    def research() -> JSONResponse:
        gone = _retired_index(database)
        needles = [name.lower() for name in gone]
        needles.extend(info["label"].lower() for info in gone.values() if info.get("label"))

        def mentions(row: dict) -> bool:
            blob = f"{row.get('title') or ''} {row.get('body') or ''} {row.get('suggestion') or ''}".lower()
            return any(needle and needle in blob for needle in needles)

        notes = [row for row in database.research(80) if not mentions(row)][:40]
        wallets = [row for row in database.wallet_reports(20) if not mentions(row)][:12]
        from btc_paper.context import condition_report
        from btc_paper.strategies import build_strategies

        labels = {item.name: getattr(item, "label", item.name) for item in build_strategies()}
        stored = [
            dict(row)
            for row in database.conn.execute(
                "SELECT * FROM strategy_conditions ORDER BY kind, strategy, bucket"
            )
            if row["strategy"] not in gone
        ]
        conditions = condition_report(stored)
        for item in conditions:
            item["label"] = labels.get(item["strategy"], item["strategy"])
        return JSONResponse({"rows": notes, "wallets": wallets, "conditions": conditions})

    @app.get("/api/review")
    def review() -> JSONResponse:
        card = database.latest_scorecard()
        gone = _retired_index(database)
        if card is not None:
            card["rows"] = [
                row for row in card.get("rows") or []
                if row.get("strategy") not in gone and row.get("status") != "retired"
            ]
        return JSONResponse({"scorecard": card})

    return app


def main() -> None:
    import uvicorn

    settings = Settings.from_env()
    uvicorn.run(
        create_app(),
        host=settings.dashboard_host,
        port=settings.dashboard_port,
        log_level="info",
    )
