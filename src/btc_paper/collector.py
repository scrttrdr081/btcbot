"""Public market discovery, CLOB books and an exchange BTC print.

Gamma:  https://gamma-api.polymarket.com/events/slug/btc-updown-{5m|15m}-{unix}
CLOB:   https://clob.polymarket.com/book?token_id=
        wss://ws-subscriptions-clob.polymarket.com/ws/market
Spot:   Coinbase public ticker, Kraken REST if Coinbase goes quiet.

Chainlink's 60-second TWAP is the resolution source. Polymarket's public RTDS
price topics now answer 400 and point at PolyBolt, which requires CLOB and
Chainlink credentials. Phase 1 stores Gamma's priceToBeat / finalPrice (those
are the official prints once Polymarket publishes them) and an exchange proxy
for the path in between. The proxy is not the settlement price.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from decimal import Decimal

import httpx
import websockets

from btc_paper.config import Settings
from btc_paper.fees import BTC_UPDOWN_TAKER_RATE
from btc_paper.probs import blended_sigma, realized_sigma, trailing_twap
from btc_paper.types import SideBook, sort_levels

log = logging.getLogger("btc_paper.collector")

WINDOWS = {"5m": 300, "15m": 900}


def window_start(now: float, duration: str) -> int:
    step = WINDOWS[duration]
    return int(now // step) * step


def winner_from_resolution(
    outcomes: list,
    prices: list,
    closed: bool,
    price_to_beat: Decimal | None,
    final_price: Decimal | None,
) -> str | None:
    """Up wins a tie. Outcome prices of 0 and 1 count, as do the published open and close."""
    if not closed:
        return None
    if "Up" in outcomes and "Down" in outcomes and len(prices) >= 2:
        up_px = Decimal(str(prices[outcomes.index("Up")]))
        down_px = Decimal(str(prices[outcomes.index("Down")]))
        if up_px >= Decimal("0.99") and down_px <= Decimal("0.01"):
            return "Up"
        if down_px >= Decimal("0.99") and up_px <= Decimal("0.01"):
            return "Down"
    if final_price is not None and price_to_beat is not None:
        return "Up" if final_price >= price_to_beat else "Down"
    return None


def slug_for(duration: str, start: int) -> str:
    return f"btc-updown-{duration}-{start}"


def _dec(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _loads(value: object, fallback):
    if value is None:
        return fallback
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return fallback
    return value


def clob_token_pair(raw: dict) -> tuple[str, str] | None:
    """Up and Down CLOB token ids from a Gamma market, as decimal strings.

    Gamma sends ``clobTokenIds`` as a JSON string. A float would already have
    lost digits, so those values are ignored.
    """
    outcomes = _loads(raw.get("outcomes"), [])
    tokens = _loads(raw.get("clobTokenIds"), [])
    if not isinstance(tokens, list) or len(tokens) < 2:
        return None
    ids: list[str] = []
    for token in tokens:
        if isinstance(token, bool) or isinstance(token, float):
            return None
        if isinstance(token, int):
            ids.append(str(token))
        elif isinstance(token, str) and token.isdigit():
            ids.append(token)
        else:
            return None
    if not isinstance(outcomes, list):
        outcomes = []
    up_index = outcomes.index("Up") if "Up" in outcomes else 0
    down_index = outcomes.index("Down") if "Down" in outcomes else 1
    if max(up_index, down_index) >= len(ids):
        return None
    return ids[up_index], ids[down_index]


def order_book_open(raw: dict) -> bool:
    """True when Gamma still has a book we can request for this market."""
    if not raw.get("enableOrderBook"):
        return False
    if raw.get("closed") or raw.get("resolutionStatus") == "resolved":
        return False
    if raw.get("acceptingOrders") is False:
        return False
    return clob_token_pair(raw) is not None


@dataclass
class TrackedMarket:
    condition_id: str
    event_id: str
    slug: str
    title: str
    duration: str
    up_token: str
    down_token: str
    start_ts: int
    end_ts: int
    tick: Decimal
    min_size: Decimal
    fee_rate: Decimal
    fee_exponent: Decimal
    lookback_seconds: int
    resolution_source: str
    price_to_beat: Decimal | None = None
    final_price: Decimal | None = None
    winner: str | None = None
    closed: bool = False
    up: SideBook = field(default_factory=lambda: SideBook((), ()))
    down: SideBook = field(default_factory=lambda: SideBook((), ()))
    book_ms: int = 0
    book_open: bool = False
    accepting_orders: bool = False


@dataclass
class SpotState:
    price: Decimal | None = None
    source: str = ""
    ts_ms: int = 0
    ticks: deque = field(default_factory=lambda: deque(maxlen=4000))

    def add(self, source: str, price: Decimal, ts_ms: int | None = None) -> None:
        now = ts_ms if ts_ms is not None else int(time.time() * 1000)
        self.price = price
        self.source = source
        self.ts_ms = now
        self.ticks.append((now, float(price)))

    def age_s(self, now_ms: int) -> float | None:
        if self.ts_ms <= 0:
            return None
        return (now_ms - self.ts_ms) / 1000

    def twap(self, now_ms: int, window_s: int) -> float | None:
        return trailing_twap(list(self.ticks), now_ms, window_s * 1000)

    def sigma(self, annual_prior: float) -> float:
        sample, count = realized_sigma(list(self.ticks))
        return blended_sigma(sample, count, annual_prior)


class Collector:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.markets: dict[str, TrackedMarket] = {}
        self.by_token: dict[str, tuple[str, str]] = {}
        self.spot = SpotState()
        self.health: dict[str, tuple[str, str]] = {}
        self._tokens: tuple[str, ...] = ()
        self._ws_send = None
        self._stop = asyncio.Event()
        self._live_books: set[str] = set()
        self._book_gone: set[str] = set()

    def stop(self) -> None:
        self._stop.set()

    def note(self, component: str, status: str, detail: str) -> None:
        self.health[component] = (status, detail)

    def books(self) -> dict[str, dict[str, SideBook]]:
        return {
            condition: {"Up": market.up, "Down": market.down}
            for condition, market in self.markets.items()
        }

    async def run(self) -> None:
        async with httpx.AsyncClient(timeout=12, headers={"User-Agent": "btc-paper/0.1"}) as client:
            self._client = client
            await asyncio.gather(
                self._gamma_loop(),
                self._rest_books_loop(),
                self._clob_ws_loop(),
                self._coinbase_loop(),
                self._kraken_loop(),
            )

    async def _gamma_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.refresh_gamma()
                await self.resolve_closed()
                self.note("gamma", "ok", f"{len(self.markets)} markets tracked")
            except Exception as exc:
                log.warning("gamma refresh failed: %s", exc)
                self.note("gamma", "down", str(exc))
            await asyncio.sleep(5)

    async def refresh_gamma(self) -> None:
        now = time.time()
        slugs: list[tuple[str, int]] = []
        for duration, step in WINDOWS.items():
            start = window_start(now, duration)
            for offset in (-step, 0, step):
                slugs.append((duration, start + offset))
        live: set[str] = set()
        for duration, start in slugs:
            slug = slug_for(duration, start)
            try:
                response = await self._client.get(f"{self.settings.gamma_url}/events/slug/{slug}")
            except httpx.HTTPError as exc:
                log.info("gamma %s: %s", slug, exc)
                continue
            if response.status_code == 404:
                continue
            response.raise_for_status()
            condition = self._ingest_event(response.json(), duration, start)
            if condition:
                live.add(condition)
        self._live_books = live
        self._drop_stale_book_tokens()

    async def resolve_closed(self) -> None:
        """Read winners for windows that already ended.

        The live poll only keeps the previous window. A result that posts
        after that window rolls off was left unresolved, so the position
        stayed on the live-trades list hours later.
        """
        db = getattr(self, "resolution_db", None)
        if db is None or self._client is None:
            return
        now = time.time()
        rows = db.conn.execute(
            """
            SELECT slug, duration, start_ts
            FROM markets
            WHERE end_ts IS NOT NULL AND end_ts < ?
              AND (winner IS NULL OR winner = '')
              AND slug IS NOT NULL AND slug != ''
              AND (
                end_ts > ?
                OR condition_id IN (
                  SELECT condition_id FROM positions WHERE run_id='live' AND status='open'
                )
              )
            ORDER BY end_ts DESC
            LIMIT 8
            """,
            (now - 15, now - 1800),
        ).fetchall()
        for row in rows:
            slug = row["slug"]
            try:
                response = await self._client.get(f"{self.settings.gamma_url}/events/slug/{slug}")
            except httpx.HTTPError as exc:
                log.info("resolve %s: %s", slug, exc)
                continue
            if response.status_code != 200:
                continue
            self._ingest_event(response.json(), row["duration"] or "5m", int(row["start_ts"] or 0))

    def _ingest_event(self, event: dict, duration: str, fallback_start: int) -> str | None:
        markets = event.get("markets") or []
        if not markets:
            return None
        raw = markets[0]
        pair = clob_token_pair(raw)
        if pair is None:
            return None
        up_token, down_token = pair
        outcomes = _loads(raw.get("outcomes"), [])
        schedule = raw.get("feeSchedule") or {}
        if isinstance(schedule, str):
            schedule = _loads(schedule, {})
        config = raw.get("cryptoMarketConfig") or {}
        if isinstance(config, str):
            config = _loads(config, {})
        meta = event.get("eventMetadata") or {}
        prices = _loads(raw.get("outcomePrices"), ["0", "0"])
        closed = bool(raw.get("closed")) or raw.get("resolutionStatus") == "resolved"
        final_price = _dec(meta.get("finalPrice"))
        price_to_beat = _dec(meta.get("priceToBeat"))
        winner = winner_from_resolution(outcomes, prices, closed, price_to_beat, final_price)
        start_ts = fallback_start
        end_ts = fallback_start + WINDOWS[duration]
        condition = raw.get("conditionId") or raw.get("condition_id")
        if not condition:
            return None
        existing = self.markets.get(condition)
        market = TrackedMarket(
            condition_id=condition,
            event_id=str(event.get("id") or ""),
            slug=raw.get("slug") or event.get("slug") or "",
            title=raw.get("question") or event.get("title") or "",
            duration=duration,
            up_token=up_token,
            down_token=down_token,
            start_ts=start_ts,
            end_ts=end_ts,
            tick=_dec(raw.get("orderPriceMinTickSize")) or Decimal("0.01"),
            min_size=_dec(raw.get("orderMinSize")) or Decimal("5"),
            fee_rate=_dec(schedule.get("rate")) or BTC_UPDOWN_TAKER_RATE,
            fee_exponent=_dec(schedule.get("exponent")) or Decimal(1),
            lookback_seconds=int(config.get("twapLookbackSeconds") or 60),
            resolution_source=str(raw.get("resolutionSource") or event.get("resolutionSource") or ""),
            price_to_beat=price_to_beat if price_to_beat is not None else (existing.price_to_beat if existing else None),
            final_price=final_price if final_price is not None else (existing.final_price if existing else None),
            winner=winner or (existing.winner if existing else None),
            closed=closed or bool(existing and existing.closed),
            up=existing.up if existing else SideBook((), ()),
            down=existing.down if existing else SideBook((), ()),
            book_ms=existing.book_ms if existing else 0,
            book_open=False,
            accepting_orders=raw.get("acceptingOrders") is True,
        )
        self.markets[condition] = market
        # Gamma can leave acceptingOrders true after the window ends. The
        # CLOB book is already gone. A token that 404s stays gone.
        book_open = order_book_open(raw) and end_ts > time.time()
        market.book_open = book_open
        for token, outcome in ((market.up_token, "Up"), (market.down_token, "Down")):
            if book_open and token not in self._book_gone:
                self.by_token[token] = (condition, outcome)
            else:
                self.by_token.pop(token, None)
        self._tokens = tuple(self.by_token)
        return condition if book_open else None

    def _drop_stale_book_tokens(self) -> None:
        """Keep book requests to tokens that are still allowed."""
        now = time.time()
        current: dict[str, tuple[str, str]] = {}
        for condition in self._live_books:
            market = self.markets.get(condition)
            if market is None:
                continue
            for token, outcome in ((market.up_token, "Up"), (market.down_token, "Down")):
                if self._may_request_book(token, market, now):
                    current[token] = (condition, outcome)
        self.by_token = current
        self._tokens = tuple(self.by_token)

    def _may_request_book(self, token: str, market: TrackedMarket, now: float) -> bool:
        """Open, still accepting orders, and the window has not ended. A 404 is permanent."""
        if token in self._book_gone:
            return False
        if market.closed:
            return False
        if not market.accepting_orders:
            return False
        if market.end_ts <= now:
            return False
        return True

    async def _rest_books_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.refresh_books_rest()
            except Exception as exc:
                log.warning("book poll failed: %s", exc)
                self.note("clob", "down", str(exc))
            await asyncio.sleep(2)

    async def refresh_books_rest(self) -> None:
        now = time.time()
        now_ms = int(now * 1000)
        tasks = []
        for token, (condition, _outcome) in list(self.by_token.items()):
            market = self.markets.get(condition)
            if market is None or not self._may_request_book(token, market, now):
                self.by_token.pop(token, None)
                continue
            tasks.append(self._fetch_book(token, market.slug or "-", now_ms))
        self._tokens = tuple(self.by_token)
        if tasks:
            await asyncio.gather(*tasks)
        fresh = [m for m in self.markets.values() if now_ms - m.book_ms < 10_000]
        self.note("clob", "ok" if fresh else "stale", f"{len(fresh)} books under 10s")

    def _drop_book_token(self, token: str, slug: str) -> None:
        """Forget a token id forever. Later Gamma refreshes cannot put it back."""
        self._book_gone.add(token)
        self.by_token.pop(token, None)
        self._tokens = tuple(self.by_token)
        log.info("dropped book token slug=%s token_id=%s", slug or "-", token)

    async def _fetch_book(self, token: str, slug: str, now_ms: int) -> None:
        if token in self._book_gone:
            return
        try:
            response = await self._client.get(
                f"{self.settings.clob_http_url}/book", params={"token_id": token}
            )
        except httpx.HTTPError as exc:
            log.info("book request failed token_id=%s slug=%s error=%s", token, slug, exc)
            return
        if response.status_code == 404:
            self._drop_book_token(token, slug)
            return
        if response.status_code != 200:
            log.info(
                "book request failed status=%s token_id=%s slug=%s",
                response.status_code, token, slug,
            )
            return
        self.apply_book(token, response.json(), now_ms)

    def apply_book(self, token: str, payload: dict, now_ms: int) -> None:
        found = self.by_token.get(token)
        if not found:
            return
        condition, outcome = found
        market = self.markets.get(condition)
        if market is None:
            return
        bids = sort_levels(payload.get("bids") or [], descending=True)[: self.settings.book_levels]
        asks = sort_levels(payload.get("asks") or [], descending=False)[: self.settings.book_levels]
        book = SideBook(bids, asks)
        if outcome == "Up":
            market.up = book
        else:
            market.down = book
        market.book_ms = now_ms

    def apply_level(self, token: str, side: str, price: str, size: str, now_ms: int) -> None:
        found = self.by_token.get(token)
        if not found:
            return
        condition, outcome = found
        market = self.markets.get(condition)
        if market is None:
            return
        book = market.up if outcome == "Up" else market.down
        levels = list(book.bids if side.upper() in {"BUY", "BID"} else book.asks)
        px = Decimal(price)
        sz = Decimal(size)
        levels = [level for level in levels if level[0] != px]
        if sz > 0:
            levels.append((px, sz))
        descending = side.upper() in {"BUY", "BID"}
        levels.sort(key=lambda level: level[0], reverse=descending)
        trimmed = tuple(levels[: self.settings.book_levels])
        if descending:
            updated = SideBook(trimmed, book.asks)
        else:
            updated = SideBook(book.bids, trimmed)
        if outcome == "Up":
            market.up = updated
        else:
            market.down = updated
        market.book_ms = now_ms

    async def _clob_ws_loop(self) -> None:
        while not self._stop.is_set():
            if not self.by_token:
                await asyncio.sleep(1)
                continue
            try:
                async with websockets.connect(
                    self.settings.clob_ws_url,
                    ping_interval=None,
                    open_timeout=10,
                    close_timeout=5,
                    max_size=8_000_000,
                ) as ws:
                    self._ws_send = ws.send
                    await self._subscribe(ws)
                    self.note("clob_ws", "ok", "market socket connected")
                    ping = asyncio.create_task(self._ping(ws))
                    try:
                        while not self._stop.is_set():
                            try:
                                raw = await asyncio.wait_for(ws.recv(), timeout=30)
                            except asyncio.TimeoutError:
                                raise ConnectionError("market socket silent for 30s")
                            if raw == "PONG":
                                continue
                            self._on_ws(raw)
                    finally:
                        ping.cancel()
                        self._ws_send = None
            except Exception as exc:
                log.info("clob websocket: %s", exc)
                self.note("clob_ws", "down", str(exc))
                await asyncio.sleep(2)

    async def _subscribe(self, ws) -> None:
        tokens = list(self.by_token)
        if not tokens:
            return
        await ws.send(json.dumps({
            "assets_ids": tokens,
            "type": "market",
            "initial_dump": True,
        }))

    async def _ping(self, ws) -> None:
        while not self._stop.is_set():
            try:
                await ws.send("PING")
            except Exception:
                return
            await asyncio.sleep(10)

    def _on_ws(self, raw: str) -> None:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return
        messages = payload if isinstance(payload, list) else [payload]
        now_ms = int(time.time() * 1000)
        for message in messages:
            if not isinstance(message, dict):
                continue
            event = message.get("event_type") or message.get("type")
            if event == "book":
                token = str(message.get("asset_id") or "")
                self.apply_book(token, message, now_ms)
            elif event == "price_change":
                changes = message.get("price_changes") or message.get("changes") or []
                token = str(message.get("asset_id") or "")
                for change in changes:
                    asset = str(change.get("asset_id") or token)
                    side = str(change.get("side") or "")
                    if "price" in change and "size" in change and side:
                        self.apply_level(asset, side, str(change["price"]), str(change["size"]), now_ms)

    async def _coinbase_loop(self) -> None:
        while not self._stop.is_set():
            try:
                async with websockets.connect(self.settings.coinbase_ws_url, ping_interval=20) as ws:
                    await ws.send(json.dumps({
                        "type": "subscribe",
                        "product_ids": ["BTC-USD"],
                        "channels": ["ticker"],
                    }))
                    async for raw in ws:
                        if self._stop.is_set():
                            return
                        message = json.loads(raw)
                        if message.get("type") == "ticker" and message.get("price"):
                            self.spot.add("coinbase", Decimal(message["price"]))
                            self.note("spot", "ok", f"coinbase {self.spot.price}")
            except Exception as exc:
                log.info("coinbase websocket: %s", exc)
                self.note("spot", "down", f"coinbase {exc}")
                await asyncio.sleep(2)

    async def _kraken_loop(self) -> None:
        while not self._stop.is_set():
            await asyncio.sleep(3)
            age = self.spot.age_s(int(time.time() * 1000))
            if age is not None and age < 5 and self.spot.source == "coinbase":
                continue
            try:
                response = await self._client.get(self.settings.kraken_ticker_url)
                response.raise_for_status()
                result = response.json().get("result") or {}
                pair = next(iter(result.values()))
                last = Decimal(str(pair["c"][0]))
                self.spot.add("kraken", last)
                self.note("spot", "ok", f"kraken {last}")
            except Exception as exc:
                if self.spot.price is None:
                    self.note("spot", "down", f"kraken {exc}")
