"""SQLite storage. One writer (the collector) and many readers (the dashboard)."""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path


SCHEMA = """
CREATE TABLE IF NOT EXISTS markets (
  condition_id TEXT PRIMARY KEY,
  event_id TEXT,
  slug TEXT,
  title TEXT,
  duration TEXT,
  up_token TEXT,
  down_token TEXT,
  start_ts INTEGER,
  end_ts INTEGER,
  tick TEXT,
  min_size TEXT,
  fee_rate TEXT,
  fee_exponent TEXT,
  lookback_seconds INTEGER,
  resolution_source TEXT,
  price_to_beat TEXT,
  final_price TEXT,
  winner TEXT,
  closed INTEGER DEFAULT 0,
  updated_ms INTEGER
);

CREATE TABLE IF NOT EXISTS snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts_ms INTEGER NOT NULL,
  condition_id TEXT NOT NULL,
  duration TEXT,
  tte_seconds REAL,
  price_to_beat TEXT,
  spot TEXT,
  spot_source TEXT,
  spot_twap TEXT,
  sigma TEXT,
  up_bid TEXT,
  up_ask TEXT,
  up_bid_sz TEXT,
  up_ask_sz TEXT,
  down_bid TEXT,
  down_ask TEXT,
  down_bid_sz TEXT,
  down_ask_sz TEXT,
  book_json TEXT
);
CREATE INDEX IF NOT EXISTS snapshots_cond_ts ON snapshots (condition_id, ts_ms);
CREATE INDEX IF NOT EXISTS snapshots_ts ON snapshots (ts_ms);

CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL,
  strategy TEXT NOT NULL,
  condition_id TEXT NOT NULL,
  outcome TEXT NOT NULL,
  decision_ms INTEGER NOT NULL,
  ready_ms INTEGER NOT NULL,
  size TEXT NOT NULL,
  max_price TEXT NOT NULL,
  edge TEXT,
  model_prob TEXT,
  reason TEXT,
  status TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fills (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  order_id INTEGER NOT NULL,
  ts_ms INTEGER NOT NULL,
  price TEXT NOT NULL,
  size TEXT NOT NULL,
  notional TEXT NOT NULL,
  fee TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS positions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL,
  strategy TEXT NOT NULL,
  condition_id TEXT NOT NULL,
  duration TEXT,
  title TEXT,
  outcome TEXT NOT NULL,
  size TEXT NOT NULL,
  notional TEXT NOT NULL,
  fees TEXT NOT NULL,
  avg_price TEXT,
  opened_ms INTEGER,
  closed_ms INTEGER,
  winner TEXT,
  payout TEXT,
  pnl TEXT,
  edge TEXT,
  model_prob TEXT,
  reason TEXT,
  status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS positions_run ON positions (run_id, strategy, status);

CREATE TABLE IF NOT EXISTS health (
  component TEXT PRIMARY KEY,
  status TEXT,
  detail TEXT,
  updated_ms INTEGER
);
"""


def _f(value: object) -> str | None:
    if value is None:
        return None
    return format(Decimal(str(value)), "f")


class Database:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def set_health(self, component: str, status: str, detail: str, updated_ms: int) -> None:
        self.conn.execute(
            """
            INSERT INTO health (component, status, detail, updated_ms)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(component) DO UPDATE SET
              status=excluded.status, detail=excluded.detail, updated_ms=excluded.updated_ms
            """,
            (component, status, detail[:500], updated_ms),
        )
        self.conn.commit()

    def health(self) -> list[dict]:
        return [dict(row) for row in self.conn.execute("SELECT * FROM health ORDER BY component")]

    def upsert_market(self, row: dict) -> None:
        self.conn.execute(
            """
            INSERT INTO markets (
              condition_id, event_id, slug, title, duration, up_token, down_token,
              start_ts, end_ts, tick, min_size, fee_rate, fee_exponent, lookback_seconds,
              resolution_source, price_to_beat, final_price, winner, closed, updated_ms
            ) VALUES (
              :condition_id, :event_id, :slug, :title, :duration, :up_token, :down_token,
              :start_ts, :end_ts, :tick, :min_size, :fee_rate, :fee_exponent, :lookback_seconds,
              :resolution_source, :price_to_beat, :final_price, :winner, :closed, :updated_ms
            )
            ON CONFLICT(condition_id) DO UPDATE SET
              title=excluded.title,
              price_to_beat=COALESCE(excluded.price_to_beat, markets.price_to_beat),
              final_price=COALESCE(excluded.final_price, markets.final_price),
              winner=COALESCE(excluded.winner, markets.winner),
              closed=excluded.closed,
              fee_rate=excluded.fee_rate,
              fee_exponent=excluded.fee_exponent,
              lookback_seconds=excluded.lookback_seconds,
              resolution_source=excluded.resolution_source,
              updated_ms=excluded.updated_ms
            """,
            row,
        )
        self.conn.commit()

    def open_markets(self) -> list[dict]:
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT * FROM markets WHERE closed=0 ORDER BY end_ts"
            )
        ]

    def market(self, condition_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM markets WHERE condition_id=?", (condition_id,)
        ).fetchone()
        return dict(row) if row else None

    def unresolved(self, now_ts: int) -> list[dict]:
        return [
            dict(row)
            for row in self.conn.execute(
                """
                SELECT * FROM markets
                WHERE winner IS NULL AND end_ts IS NOT NULL AND end_ts <= ?
                ORDER BY end_ts DESC LIMIT 40
                """,
                (now_ts,),
            )
        ]

    def insert_snapshot(self, row: dict) -> None:
        columns = [
            "ts_ms", "condition_id", "duration", "tte_seconds", "price_to_beat",
            "spot", "spot_source", "spot_twap", "sigma",
            "up_bid", "up_ask", "up_bid_sz", "up_ask_sz",
            "down_bid", "down_ask", "down_bid_sz", "down_ask_sz", "book_json",
        ]
        placeholders = ",".join("?" for _ in columns)
        self.conn.execute(
            f"INSERT INTO snapshots ({','.join(columns)}) VALUES ({placeholders})",
            [row.get(column) for column in columns],
        )
        self.conn.commit()

    def snapshot_count_since(self, ts_ms: int) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM snapshots WHERE ts_ms>=?", (ts_ms,)
        ).fetchone()
        return int(row["n"])

    def latest_snapshots(self) -> list[dict]:
        return [
            dict(row)
            for row in self.conn.execute(
                """
                SELECT s.* FROM snapshots s
                JOIN (
                  SELECT condition_id, MAX(id) AS id FROM snapshots GROUP BY condition_id
                ) latest ON latest.id = s.id
                """
            )
        ]

    def snapshots_between(self, start_ms: int | None = None) -> list[dict]:
        if start_ms is None:
            rows = self.conn.execute("SELECT * FROM snapshots ORDER BY ts_ms, id")
        else:
            rows = self.conn.execute(
                "SELECT * FROM snapshots WHERE ts_ms>=? ORDER BY ts_ms, id",
                (start_ms,),
            )
        return [dict(row) for row in rows]

    def prune_snapshots(self, older_than_ms: int) -> int:
        cur = self.conn.execute("DELETE FROM snapshots WHERE ts_ms < ?", (older_than_ms,))
        self.conn.commit()
        return cur.rowcount

    def insert_order(self, row: dict) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO orders (
              run_id, strategy, condition_id, outcome, decision_ms, ready_ms,
              size, max_price, edge, model_prob, reason, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["run_id"], row["strategy"], row["condition_id"], row["outcome"],
                row["decision_ms"], row["ready_ms"], _f(row["size"]), _f(row["max_price"]),
                _f(row.get("edge")), None if row.get("model_prob") is None else str(row["model_prob"]),
                row.get("reason"), row["status"],
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def set_order_status(self, order_id: int, status: str) -> None:
        self.conn.execute("UPDATE orders SET status=? WHERE id=?", (status, order_id))
        self.conn.commit()

    def insert_fill(self, order_id: int, ts_ms: int, price, size, notional, fee) -> None:
        self.conn.execute(
            """
            INSERT INTO fills (order_id, ts_ms, price, size, notional, fee)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (order_id, ts_ms, _f(price), _f(size), _f(notional), _f(fee)),
        )
        self.conn.commit()

    def add_leg(
        self,
        *,
        run_id: str,
        strategy: str,
        condition_id: str,
        duration: str,
        title: str,
        outcome: str,
        size: Decimal,
        notional: Decimal,
        fee: Decimal,
        edge,
        model_prob,
        reason: str,
        now_ms: int,
    ) -> None:
        row = self.conn.execute(
            """
            SELECT * FROM positions
            WHERE run_id=? AND strategy=? AND condition_id=? AND outcome=? AND status='open'
            """,
            (run_id, strategy, condition_id, outcome),
        ).fetchone()
        if row is None:
            avg = notional / size if size else None
            self.conn.execute(
                """
                INSERT INTO positions (
                  run_id, strategy, condition_id, duration, title, outcome,
                  size, notional, fees, avg_price, opened_ms, edge, model_prob, reason, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open')
                """,
                (
                    run_id, strategy, condition_id, duration, title, outcome,
                    _f(size), _f(notional), _f(fee), _f(avg), now_ms,
                    _f(edge), None if model_prob is None else str(model_prob), reason,
                ),
            )
        else:
            new_size = Decimal(row["size"]) + size
            new_notional = Decimal(row["notional"]) + notional
            new_fees = Decimal(row["fees"]) + fee
            avg = new_notional / new_size if new_size else None
            self.conn.execute(
                """
                UPDATE positions
                SET size=?, notional=?, fees=?, avg_price=?, reason=?
                WHERE id=?
                """,
                (_f(new_size), _f(new_notional), _f(new_fees), _f(avg), reason, row["id"]),
            )
        self.conn.commit()

    def open_positions(self, run_id: str = "live") -> list[dict]:
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT * FROM positions WHERE run_id=? AND status='open' ORDER BY opened_ms DESC",
                (run_id,),
            )
        ]

    def positions(self, run_id: str = "live") -> list[dict]:
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT * FROM positions WHERE run_id=? ORDER BY COALESCE(closed_ms, opened_ms)",
                (run_id,),
            )
        ]

    def settle(self, condition_id: str, winner: str, closed_ms: int, run_id: str = "live") -> int:
        from btc_paper.metrics import settle_leg

        rows = self.conn.execute(
            """
            SELECT * FROM positions
            WHERE run_id=? AND condition_id=? AND status='open'
            """,
            (run_id, condition_id),
        ).fetchall()
        for row in rows:
            payout, pnl = settle_leg(
                Decimal(row["size"]),
                Decimal(row["notional"]),
                Decimal(row["fees"]),
                row["outcome"],
                winner,
            )
            self.conn.execute(
                """
                UPDATE positions
                SET status='settled', winner=?, payout=?, pnl=?, closed_ms=?
                WHERE id=?
                """,
                (winner, _f(payout), _f(pnl), closed_ms, row["id"]),
            )
        if rows:
            self.conn.commit()
        return len(rows)

    def recent_fills(self, run_id: str = "live", limit: int = 30) -> list[dict]:
        return [
            dict(row)
            for row in self.conn.execute(
                """
                SELECT f.ts_ms, f.price, f.size, f.notional, f.fee,
                       o.strategy, o.condition_id, o.outcome, o.reason, o.edge, o.status
                FROM fills f JOIN orders o ON o.id = f.order_id
                WHERE o.run_id=?
                ORDER BY f.id DESC LIMIT ?
                """,
                (run_id, limit),
            )
        ]

    def run_ids(self) -> list[str]:
        return [
            row["run_id"]
            for row in self.conn.execute(
                "SELECT DISTINCT run_id FROM positions ORDER BY run_id"
            )
        ]
