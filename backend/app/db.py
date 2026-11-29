from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from app.config import DB_PATH


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS boards (
          id INTEGER PRIMARY KEY,
          name TEXT NOT NULL,
          timeout_sec INTEGER NOT NULL DEFAULT 8,
          latch_state TEXT NOT NULL DEFAULT '开闩',
          feed_generation INTEGER NOT NULL DEFAULT 1,
          last_feed_at TEXT,
          note TEXT
        );
        CREATE TABLE IF NOT EXISTS feed_ticks (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          generation INTEGER NOT NULL,
          at TEXT NOT NULL,
          source TEXT NOT NULL DEFAULT '人工',
          FOREIGN KEY(board_id) REFERENCES boards(id)
        );
        CREATE TABLE IF NOT EXISTS latch_events (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          action TEXT NOT NULL,
          generation INTEGER NOT NULL,
          at TEXT NOT NULL,
          detail TEXT,
          FOREIGN KEY(board_id) REFERENCES boards(id)
        );
        CREATE TABLE IF NOT EXISTS reset_windows (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          status TEXT NOT NULL,
          opened_at TEXT NOT NULL,
          closes_at TEXT,
          forbid_write INTEGER NOT NULL DEFAULT 1,
          frozen_sec INTEGER,
          follow_version INTEGER NOT NULL DEFAULT 0,
          policy TEXT NOT NULL DEFAULT '冻结秒',
          settled_sec INTEGER,
          settled_at TEXT,
          settle_result TEXT,
          fail_echo_sec INTEGER,
          FOREIGN KEY(board_id) REFERENCES boards(id)
        );
        CREATE TABLE IF NOT EXISTS write_attempts (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          payload TEXT NOT NULL,
          result TEXT NOT NULL,
          at TEXT NOT NULL,
          note TEXT,
          FOREIGN KEY(board_id) REFERENCES boards(id)
        );
        CREATE TABLE IF NOT EXISTS miss_ledgers (
          id INTEGER PRIMARY KEY,
          board_id INTEGER NOT NULL,
          status TEXT NOT NULL,
          opened_at TEXT NOT NULL,
          closed_at TEXT,
          detail TEXT NOT NULL,
          FOREIGN KEY(board_id) REFERENCES boards(id)
        );
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY,
          kind TEXT NOT NULL,
          ref TEXT,
          detail TEXT NOT NULL,
          at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        -- 拨窗长流水：每次拨杆一档，全局有序留痕
        CREATE TABLE IF NOT EXISTS sec_dial_log (
          id INTEGER PRIMARY KEY,
          old_sec INTEGER NOT NULL,
          new_sec INTEGER NOT NULL,
          at TEXT NOT NULL,
          note TEXT
        );
        -- 对读跟随格：每个在途窗对每档拨杆是否跟随，逐窗逐档可核
        CREATE TABLE IF NOT EXISTS window_follow_trace (
          id INTEGER PRIMARY KEY,
          window_id INTEGER NOT NULL,
          board_id INTEGER NOT NULL,
          version INTEGER NOT NULL,
          policy TEXT NOT NULL,
          applied_sec INTEGER NOT NULL,
          frozen_sec INTEGER NOT NULL,
          rule_sec INTEGER NOT NULL,
          changed INTEGER NOT NULL,
          at TEXT NOT NULL,
          note TEXT,
          FOREIGN KEY(window_id) REFERENCES reset_windows(id)
        );
        -- 关窗账：每扇窗收口一笔，结算秒数与失败回显落账
        CREATE TABLE IF NOT EXISTS window_settlements (
          id INTEGER PRIMARY KEY,
          window_id INTEGER NOT NULL,
          board_id INTEGER NOT NULL,
          policy TEXT NOT NULL,
          result TEXT NOT NULL,
          settled_sec INTEGER,
          frozen_sec INTEGER NOT NULL,
          rule_sec_at_close INTEGER,
          fail_echo_sec INTEGER,
          at TEXT NOT NULL,
          note TEXT,
          FOREIGN KEY(window_id) REFERENCES reset_windows(id)
        );
        """
    )
    _migrate_columns(conn)


def _migrate_columns(conn: sqlite3.Connection) -> None:
    """对旧库做幂等加列；历史在途窗按当时板规秒回补冻结秒。"""
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(reset_windows)").fetchall()}
    add_columns = {
        "frozen_sec": "INTEGER",
        "follow_version": "INTEGER NOT NULL DEFAULT 0",
        "policy": "TEXT NOT NULL DEFAULT '冻结秒'",
        "settled_sec": "INTEGER",
        "settled_at": "TEXT",
        "settle_result": "TEXT",
        "fail_echo_sec": "INTEGER",
    }
    for name, decl in add_columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE reset_windows ADD COLUMN {name} {decl}")
    row = conn.execute(
        "SELECT value FROM settings WHERE key='reset_window_sec'"
    ).fetchone()
    fallback = int(row["value"]) if row and str(row["value"]).isdigit() else 20
    conn.execute(
        "UPDATE reset_windows SET frozen_sec=? WHERE frozen_sec IS NULL",
        (fallback,),
    )
    conn.execute(
        "UPDATE reset_windows SET policy='冻结秒' WHERE policy IS NULL OR policy=''"
    )
