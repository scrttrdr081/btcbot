import asyncio
import logging
import time

from btc_paper.collector import Collector, clob_token_pair, order_book_open
from btc_paper.config import Settings


def _market(token_up: str, token_down: str, *, closed: bool, accepting: bool, status: str) -> dict:
    return {
        "id": "e1",
        "slug": "btc-updown-5m-100",
        "markets": [{
            "conditionId": "cond-" + token_up[-3:],
            "slug": "btc-updown-5m-100",
            "question": "Bitcoin Up or Down",
            "outcomes": '["Up", "Down"]',
            "clobTokenIds": f'["{token_up}", "{token_down}"]',
            "enableOrderBook": True,
            "closed": closed,
            "acceptingOrders": accepting,
            "resolutionStatus": status,
            "orderPriceMinTickSize": "0.01",
            "orderMinSize": "5",
        }],
    }


def test_closed_market_is_not_a_book_target():
    raw = _market("111", "222", closed=True, accepting=False, status="resolved")["markets"][0]
    assert clob_token_pair(raw) == ("111", "222")
    assert order_book_open(raw) is False
    live = _market("333", "444", closed=False, accepting=True, status="active")["markets"][0]
    assert order_book_open(live) is True


def test_only_open_tokens_stay_on_the_poll_list():
    collector = Collector(Settings.from_env())
    dead = collector._ingest_event(
        _market("111", "222", closed=True, accepting=False, status="resolved"), "5m", 100,
    )
    live = collector._ingest_event(
        _market("333", "444", closed=False, accepting=True, status="active"), "5m", int(time.time()),
    )
    assert dead is None
    assert live is not None
    collector._live_books = {live}
    collector.by_token["999"] = ("old-condition", "Up")
    collector._drop_stale_book_tokens()
    assert set(collector.by_token) == {"333", "444"}
    expired = collector._ingest_event(
        _market("777", "888", closed=False, accepting=True, status="active"), "5m", int(time.time()) - 600,
    )
    assert expired is None
    assert "777" not in collector.by_token


def test_a_404_drops_the_token_and_logs_the_slug(caplog):
    collector = Collector(Settings.from_env())
    live = collector._ingest_event(
        _market("555", "666", closed=False, accepting=True, status="active"), "5m", int(time.time()),
    )
    collector._live_books = {live}

    class Response:
        status_code = 404

        def json(self):
            return {}

    class Client:
        async def get(self, url, params=None):
            return Response()

    collector._client = Client()
    with caplog.at_level(logging.INFO):
        asyncio.run(collector._fetch_book("555", "btc-updown-5m-100", 1_000))
    assert "555" not in collector.by_token
    assert "666" in collector.by_token
    assert "token_id=555" in caplog.text
    assert "slug=btc-updown-5m-100" in caplog.text
    again = collector._ingest_event(
        _market("555", "666", closed=False, accepting=True, status="active"), "5m", int(time.time()),
    )
    collector._live_books = {again}
    collector._drop_stale_book_tokens()
    assert "555" not in collector.by_token

    calls = []

    class Counting:
        async def get(self, url, params=None):
            calls.append(params["token_id"])
            return Response()

    collector._client = Counting()
    collector.by_token["555"] = (live, "Up")
    collector.markets[live].end_ts = int(time.time()) - 1
    asyncio.run(collector.refresh_books_rest())
    assert calls == []
