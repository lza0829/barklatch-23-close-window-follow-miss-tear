"""旧库迁移：新增列幂等，历史在途窗按当时板规秒回补冻结秒。"""
from __future__ import annotations

import sqlite3

from app.db import init_schema
from app.services.window_policy import FROZEN


def test_migration_backfills_legacy_open_window(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy.db"
    # 手工搭一个只有旧 schema 的库
    conn = sqlite3.connect(legacy)
    conn.executescript(
        """
        CREATE TABLE boards (
          id INTEGER PRIMARY KEY, name TEXT, timeout_sec INTEGER,
          latch_state TEXT, feed_generation INTEGER, last_feed_at TEXT, note TEXT
        );
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE reset_windows (
          id INTEGER PRIMARY KEY, board_id INTEGER, status TEXT,
          opened_at TEXT, closes_at TEXT, forbid_write INTEGER DEFAULT 1
        );
        INSERT INTO boards VALUES (1,'旧板',8,'已扳闩',1,NULL,'');
        INSERT INTO settings VALUES ('reset_window_sec','17');
        INSERT INTO reset_windows(id, board_id, status, opened_at, closes_at, forbid_write)
          VALUES (1, 1, '开窗', '2026-11-29T09:00:00+00:00', NULL, 1);
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("BARKLATCH_DB", str(legacy))
    # connect() 统一 row_factory=Row，迁移内用列名访问；测试连接对齐
    c = sqlite3.connect(legacy)
    c.row_factory = sqlite3.Row
    init_schema(c)
    c.commit()

    cols = {r["name"] for r in c.execute("PRAGMA table_info(reset_windows)").fetchall()}
    assert {"frozen_sec", "follow_version", "policy", "settled_sec",
            "settle_result", "fail_echo_sec"} <= cols
    row = c.execute("SELECT * FROM reset_windows WHERE id=1").fetchone()
    assert row["frozen_sec"] == 17          # 按当时板规回补
    assert row["policy"] == FROZEN
    assert row["follow_version"] == 0
    c.close()

    # 再跑一次迁移，幂等不报错、不重复加列
    c2 = sqlite3.connect(legacy)
    c2.row_factory = sqlite3.Row
    init_schema(c2)
    c2.commit()
    c2.close()
