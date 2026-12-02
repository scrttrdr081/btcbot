"""SQLite storage. One writer (the collector) and many readers (the dashboard)."""

from __future__ import annotations

import sqlite3
import threading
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

CREATE TABLE IF NOT EXISTS strategy_registry (
  name TEXT PRIMARY KEY,
  status TEXT NOT NULL,
  version TEXT NOT NULL,
  thesis TEXT,
  params_json TEXT,
  updated_ms INTEGER
);

CREATE TABLE IF NOT EXISTS strategy_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  version TEXT NOT NULL,
  status TEXT NOT NULL,
  thesis TEXT,
  params_json TEXT,
  note TEXT,
  created_ms INTEGER
);

CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts_ms INTEGER NOT NULL,
  run_id TEXT,
  strategy TEXT NOT NULL,
  version TEXT,
  condition_id TEXT,
  outcome TEXT,
  action TEXT,
  approved INTEGER NOT NULL,
  limit_reason TEXT,
  signal_reason TEXT
);

CREATE TABLE IF NOT EXISTS research_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts_ms INTEGER NOT NULL,
  kind TEXT,
  title TEXT,
  body TEXT
);

CREATE TABLE IF NOT EXISTS scorecards (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts_ms INTEGER NOT NULL,
  body_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS setup_grades (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts_ms INTEGER NOT NULL,
  run_id TEXT,
  strategy TEXT NOT NULL,
  condition_id TEXT,
  outcome TEXT,
  grade TEXT NOT NULL,
  win_rate TEXT,
  sample INTEGER,
  base_size TEXT,
  sized_size TEXT,
  allowed INTEGER NOT NULL,
  reason TEXT
);

CREATE TABLE IF NOT EXISTS trade_journal (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  position_id INTEGER UNIQUE,
  closed_ms INTEGER NOT NULL,
  run_id TEXT,
  strategy TEXT NOT NULL,
  condition_id TEXT,
  duration TEXT,
  title TEXT,
  outcome TEXT,
  size TEXT,
  entry TEXT,
  notional TEXT,
  fees TEXT,
  edge TEXT,
  model_prob TEXT,
  reason TEXT,
  winner TEXT,
  pnl TEXT,
  hour_mst INTEGER,
  liq_touch TEXT,
  liq_book TEXT,
  liq_bucket TEXT
);

CREATE TABLE IF NOT EXISTS usage_budget (
  day TEXT NOT NULL,
  kind TEXT NOT NULL,
  calls INTEGER NOT NULL,
  PRIMARY KEY (day, kind)
);

CREATE TABLE IF NOT EXISTS strategy_conditions (
  strategy TEXT NOT NULL,
  kind TEXT NOT NULL,
  bucket TEXT NOT NULL,
  trades INTEGER NOT NULL,
  wins INTEGER NOT NULL,
  pnl TEXT NOT NULL,
  PRIMARY KEY (strategy, kind, bucket)
);

CREATE TABLE IF NOT EXISTS research_proposals (
  name TEXT PRIMARY KEY,
  duration TEXT NOT NULL,
  outcome TEXT NOT NULL,
  ask_lo TEXT NOT NULL,
  ask_hi TEXT NOT NULL,
  sample INTEGER NOT NULL,
  pnl TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  created_ms INTEGER
);

CREATE TABLE IF NOT EXISTS strategy_iterations (
  name TEXT PRIMARY KEY,
  parent TEXT NOT NULL,
  allowed_json TEXT NOT NULL,
  note TEXT,
  created_ms INTEGER
);

CREATE TABLE IF NOT EXISTS wallet_reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts_ms INTEGER NOT NULL,
  address TEXT NOT NULL,
  name TEXT,
  realized_pnl TEXT,
  fees TEXT,
  btc_markets INTEGER,
  pair_markets INTEGER,
  median_pair_cost TEXT,
  one_sided INTEGER,
  one_sided_pnl TEXT,
  pair_pnl TEXT,
  suggestion TEXT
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
        # The desk serves several requests at once. One shared connection
        # throws InterfaceError under that load and the page looks frozen.
        self._local = threading.local()
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._connect()
            self._local.conn = conn
        return conn

    def _migrate(self) -> None:
        order_cols = {row[1] for row in self.conn.execute("PRAGMA table_info(orders)")}
        if "action" not in order_cols:
            self.conn.execute("ALTER TABLE orders ADD COLUMN action TEXT DEFAULT 'buy'")
        if "style" not in order_cols:
            self.conn.execute("ALTER TABLE orders ADD COLUMN style TEXT DEFAULT 'taker'")
        pos_cols = {row[1] for row in self.conn.execute("PRAGMA table_info(positions)")}
        if "realized_pnl" not in pos_cols:
            self.conn.execute("ALTER TABLE positions ADD COLUMN realized_pnl TEXT DEFAULT '0'")
        for column, typed in (
            ("hour_mst", "INTEGER"),
            ("liq_touch", "TEXT"),
            ("liq_book", "TEXT"),
            ("liq_bucket", "TEXT"),
        ):
            if column not in pos_cols:
                self.conn.execute(f"ALTER TABLE positions ADD COLUMN {column} {typed}")
        journal_cols = {row[1] for row in self.conn.execute("PRAGMA table_info(trade_journal)")}
        for column, typed in (
            ("hour_mst", "INTEGER"),
            ("liq_touch", "TEXT"),
            ("liq_book", "TEXT"),
            ("liq_bucket", "TEXT"),
        ):
            if column not in journal_cols:
                self.conn.execute(f"ALTER TABLE trade_journal ADD COLUMN {column} {typed}")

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
        """Drop old books only for markets we never traded.

        Positions, orders, fills, grades, and the trade journal are not pruned.
        """
        cur = self.conn.execute(
            """
            DELETE FROM snapshots
            WHERE ts_ms < ?
              AND condition_id NOT IN (SELECT DISTINCT condition_id FROM positions)
              AND condition_id NOT IN (SELECT DISTINCT condition_id FROM trade_journal)
            """,
            (older_than_ms,),
        )
        self.conn.commit()
        return cur.rowcount

    def insert_order(self, row: dict) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO orders (
              run_id, strategy, condition_id, outcome, decision_ms, ready_ms,
              size, max_price, edge, model_prob, reason, status, action, style
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["run_id"], row["strategy"], row["condition_id"], row["outcome"],
                row["decision_ms"], row["ready_ms"], _f(row["size"]), _f(row["max_price"]),
                _f(row.get("edge")), None if row.get("model_prob") is None else str(row["model_prob"]),
                row.get("reason"), row["status"],
                row.get("action") or "buy", row.get("style") or "taker",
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
            from btc_paper.context import context_for

            avg = notional / size if size else None
            ctx = context_for(self, condition_id, outcome, now_ms)
            self.conn.execute(
                """
                INSERT INTO positions (
                  run_id, strategy, condition_id, duration, title, outcome,
                  size, notional, fees, avg_price, opened_ms, edge, model_prob, reason, status,
                  hour_mst, liq_touch, liq_book, liq_bucket
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)
                """,
                (
                    run_id, strategy, condition_id, duration, title, outcome,
                    _f(size), _f(notional), _f(fee), _f(avg), now_ms,
                    _f(edge), None if model_prob is None else str(model_prob), reason,
                    ctx["hour_mst"], _f(ctx["liq_touch"]), _f(ctx["liq_book"]), ctx["liq_bucket"],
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
            payout, leg_pnl = settle_leg(
                Decimal(row["size"]),
                Decimal(row["notional"]),
                Decimal(row["fees"]),
                row["outcome"],
                winner,
            )
            prior = Decimal(row["realized_pnl"] or "0") if "realized_pnl" in row.keys() else Decimal("0")
            pnl = prior + leg_pnl
            self.conn.execute(
                """
                UPDATE positions
                SET status='settled', winner=?, payout=?, pnl=?, closed_ms=?
                WHERE id=?
                """,
                (winner, _f(payout), _f(pnl), closed_ms, row["id"]),
            )
            self._insert_journal(row, closed_ms, _f(pnl), winner)
        if rows:
            self.conn.commit()
            from btc_paper.context import refresh_conditions
            refresh_conditions(self)
        return len(rows)

    def backfill_journal(self) -> int:
        """Copy settled trades that were closed before the journal existed."""
        rows = self.conn.execute(
            """
            SELECT * FROM positions
            WHERE status IN ('settled', 'closed')
              AND id NOT IN (SELECT position_id FROM trade_journal WHERE position_id IS NOT NULL)
            """
        ).fetchall()
        for row in rows:
            self._insert_journal(row, row["closed_ms"] or 0, row["pnl"], row["winner"])
        if rows:
            self.conn.commit()
        return len(rows)

    def _insert_journal(self, row, closed_ms, pnl, winner) -> None:
        keys = row.keys()
        self.conn.execute(
            """
            INSERT INTO trade_journal (
              position_id, closed_ms, run_id, strategy, condition_id, duration, title,
              outcome, size, entry, notional, fees, edge, model_prob, reason, winner, pnl,
              hour_mst, liq_touch, liq_book, liq_bucket
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(position_id) DO NOTHING
            """,
            (
                row["id"], closed_ms, row["run_id"], row["strategy"], row["condition_id"],
                row["duration"], row["title"], row["outcome"], row["size"], row["avg_price"],
                row["notional"], row["fees"], row["edge"], row["model_prob"], row["reason"],
                winner, pnl,
                row["hour_mst"] if "hour_mst" in keys else None,
                row["liq_touch"] if "liq_touch" in keys else None,
                row["liq_book"] if "liq_book" in keys else None,
                row["liq_bucket"] if "liq_bucket" in keys else None,
            ),
        )

    def recent_fills(self, run_id: str = "live", limit: int = 30) -> list[dict]:
        return [
            dict(row)
            for row in self.conn.execute(
                """
                SELECT f.ts_ms, f.price, f.size, f.notional, f.fee,
                       o.strategy, o.condition_id, o.outcome, o.reason, o.edge, o.status, o.action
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

    def reduce_leg(
        self,
        *,
        run_id: str,
        strategy: str,
        condition_id: str,
        outcome: str,
        size: Decimal,
        proceeds: Decimal,
        fee: Decimal,
        now_ms: int,
        reason: str,
    ) -> Decimal | None:
        """Sell ``size`` shares. Returns realized P&L for the clip, or None if the position is too small."""
        row = self.conn.execute(
            """
            SELECT * FROM positions
            WHERE run_id=? AND strategy=? AND condition_id=? AND outcome=? AND status='open'
            """,
            (run_id, strategy, condition_id, outcome),
        ).fetchone()
        if row is None:
            return None
        held = Decimal(row["size"])
        if held <= 0 or size > held + Decimal("0.0000001"):
            return None
        sold = min(size, held)
        frac = sold / held
        cost = (Decimal(row["notional"]) + Decimal(row["fees"])) * frac
        realized = proceeds - fee - cost
        prior = Decimal(row["realized_pnl"] or "0")
        new_realized = prior + realized
        new_size = held - sold
        if new_size <= Decimal("0.0000001"):
            self.conn.execute(
                """
                UPDATE positions
                SET size='0', notional='0', fees='0', realized_pnl=?, pnl=?,
                    status='closed', closed_ms=?, reason=?
                WHERE id=?
                """,
                (_f(new_realized), _f(new_realized), now_ms, reason, row["id"]),
            )
        else:
            new_notional = Decimal(row["notional"]) * (Decimal(1) - frac)
            new_fees = Decimal(row["fees"]) * (Decimal(1) - frac)
            avg = new_notional / new_size if new_size else None
            self.conn.execute(
                """
                UPDATE positions
                SET size=?, notional=?, fees=?, avg_price=?, realized_pnl=?, reason=?
                WHERE id=?
                """,
                (_f(new_size), _f(new_notional), _f(new_fees), _f(avg), _f(new_realized), reason, row["id"]),
            )
        self.conn.commit()
        if new_size <= Decimal("0.0000001"):
            closed = self.conn.execute("SELECT * FROM positions WHERE id=?", (row["id"],)).fetchone()
            if closed is not None:
                self._insert_journal(closed, now_ms, _f(new_realized), closed["winner"])
                self.conn.commit()
                from btc_paper.context import refresh_conditions
                refresh_conditions(self)
        return realized

    def record_setup(self, row: dict) -> None:
        self.conn.execute(
            """
            INSERT INTO setup_grades (
              ts_ms, run_id, strategy, condition_id, outcome, grade, win_rate,
              sample, base_size, sized_size, allowed, reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["ts_ms"], row.get("run_id"), row["strategy"], row.get("condition_id"),
                row.get("outcome"), row["grade"],
                None if row.get("win_rate") is None else f"{row['win_rate']:.4f}",
                row.get("sample"), _f(row.get("base_size")), _f(row.get("sized_size")),
                1 if row["allowed"] else 0, row.get("reason"),
            ),
        )
        self.conn.commit()

    def record_approval(self, row: dict) -> None:
        self.conn.execute(
            """
            INSERT INTO approvals (
              ts_ms, run_id, strategy, version, condition_id, outcome, action,
              approved, limit_reason, signal_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["ts_ms"], row.get("run_id"), row["strategy"], row.get("version"),
                row.get("condition_id"), row.get("outcome"), row.get("action"),
                1 if row["approved"] else 0, row.get("limit_reason"), row.get("signal_reason"),
            ),
        )
        self.conn.commit()

    def approvals(self, limit: int = 80, strategy: str | None = None) -> list[dict]:
        if strategy:
            rows = self.conn.execute(
                "SELECT * FROM approvals WHERE strategy=? ORDER BY id DESC LIMIT ?",
                (strategy, limit),
            )
        else:
            rows = self.conn.execute("SELECT * FROM approvals ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(row) for row in rows]

    def upsert_strategy(
        self,
        name: str,
        status: str,
        version: str,
        thesis: str,
        params_json: str,
        now_ms: int,
        note: str,
        keep_status: bool = False,
    ) -> None:
        current = self.conn.execute(
            "SELECT status, version FROM strategy_registry WHERE name=?", (name,)
        ).fetchone()
        if current is not None and current["status"] == "retired":
            status = "retired"
        elif current is not None and keep_status:
            status = current["status"]
        changed = current is None or current["version"] != version
        self.conn.execute(
            """
            INSERT INTO strategy_registry (name, status, version, thesis, params_json, updated_ms)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
              status=excluded.status,
              version=excluded.version,
              thesis=excluded.thesis,
              params_json=excluded.params_json,
              updated_ms=excluded.updated_ms
            """,
            (name, status, version, thesis, params_json, now_ms),
        )
        if changed:
            self.conn.execute(
                """
                INSERT INTO strategy_versions (name, version, status, thesis, params_json, note, created_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (name, version, status, thesis, params_json, note, now_ms),
            )
        self.conn.commit()

    def set_strategy_status(self, name: str, status: str, note: str, now_ms: int) -> bool:
        """Change paper/candidate/retired without a version bump.

        A retired row stays retired. The runner will not put it back on.
        """
        current = self.conn.execute(
            "SELECT status, version, thesis, params_json FROM strategy_registry WHERE name=?",
            (name,),
        ).fetchone()
        if current is None:
            return False
        if current["status"] == "retired" or current["status"] == status:
            return False
        self.conn.execute(
            "UPDATE strategy_registry SET status=?, updated_ms=? WHERE name=?",
            (status, now_ms, name),
        )
        self.conn.execute(
            """
            INSERT INTO strategy_versions (name, version, status, thesis, params_json, note, created_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (name, current["version"], status, current["thesis"], current["params_json"], note, now_ms),
        )
        self.conn.commit()
        return True

    def strategies(self) -> list[dict]:
        return [dict(row) for row in self.conn.execute("SELECT * FROM strategy_registry ORDER BY name")]

    def strategy(self, name: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM strategy_registry WHERE name=?", (name,)).fetchone()
        return dict(row) if row else None

    def versions(self, name: str) -> list[dict]:
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT * FROM strategy_versions WHERE name=? ORDER BY id", (name,)
            )
        ]

    def paper_names(self) -> set[str]:
        return {
            row["name"]
            for row in self.conn.execute("SELECT name FROM strategy_registry WHERE status='paper'")
        }

    def add_research(self, ts_ms: int, kind: str, title: str, body: str) -> None:
        self.conn.execute(
            "INSERT INTO research_log (ts_ms, kind, title, body) VALUES (?, ?, ?, ?)",
            (ts_ms, kind, title, body),
        )
        self.conn.commit()

    def add_wallet_report(self, row: dict) -> None:
        self.conn.execute(
            """
            INSERT INTO wallet_reports (
              ts_ms, address, name, realized_pnl, fees, btc_markets, pair_markets,
              median_pair_cost, one_sided, one_sided_pnl, pair_pnl, suggestion
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["ts_ms"], row["address"], row.get("name"), row.get("realized_pnl"),
                row.get("fees"), row.get("btc_markets"), row.get("pair_markets"),
                row.get("median_pair_cost"), row.get("one_sided"), row.get("one_sided_pnl"),
                row.get("pair_pnl"), row.get("suggestion"),
            ),
        )
        self.conn.commit()

    def wallet_reports(self, limit: int = 30) -> list[dict]:
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT * FROM wallet_reports ORDER BY id DESC LIMIT ?", (limit,)
            )
        ]

    def research(self, limit: int = 40) -> list[dict]:
        return [
            dict(row)
            for row in self.conn.execute(
                "SELECT * FROM research_log ORDER BY id DESC LIMIT ?", (limit,)
            )
        ]

    def add_scorecard(self, ts_ms: int, body: dict) -> None:
        import json
        self.conn.execute(
            "INSERT INTO scorecards (ts_ms, body_json) VALUES (?, ?)",
            (ts_ms, json.dumps(body)),
        )
        self.conn.commit()

    def latest_scorecard(self) -> dict | None:
        import json
        row = self.conn.execute("SELECT * FROM scorecards ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            return None
        body = json.loads(row["body_json"])
        body["ts_ms"] = row["ts_ms"]
        return body

    def spread_stats(self, since_ms: int) -> dict:
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS n,
                   AVG(CASE WHEN up_ask IS NOT NULL AND up_bid IS NOT NULL
                            THEN CAST(up_ask AS REAL) - CAST(up_bid AS REAL) END) AS up_spread,
                   SUM(CASE WHEN up_ask IS NOT NULL AND CAST(up_ask AS REAL) <= 0.10 THEN 1 ELSE 0 END) AS cheap_up,
                   SUM(CASE WHEN down_ask IS NOT NULL AND CAST(down_ask AS REAL) <= 0.10 THEN 1 ELSE 0 END) AS cheap_down
            FROM snapshots WHERE ts_ms >= ?
            """,
            (since_ms,),
        ).fetchone()
        return dict(row) if row else {"n": 0}
