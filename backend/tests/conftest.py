from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

# 测试用独立临时库，且在导入 app 之前钉住路径
_tmp = tempfile.TemporaryDirectory()
os.environ["BARKLATCH_DB"] = str(Path(_tmp.name) / "test_barklatch.db")

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

from app.db import db  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import seed_if_empty  # noqa: E402


@pytest.fixture(scope="session")
def client():
    # 每个测试会话一个干净库
    db_path = Path(os.environ["BARKLATCH_DB"])
    if db_path.exists():
        db_path.unlink()
    seed_if_empty()
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def conn():
    with db() as c:
        yield c


@pytest.fixture()
def make_board(client):
    def _make(name="测试板", timeout_sec=8):
        r = client.post("/api/板卡", json={"name": name, "timeout_sec": timeout_sec})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    return _make


@pytest.fixture()
def open_latched_window(client, make_board):
    """开窗夹具：扳闩即开窗，返回 (board_id, window_id, frozen_sec)。"""

    def _open(initial_sec: int | None = None):
        bid = make_board()
        if initial_sec is not None:
            # 夹具布初值走直写板规，不走拨档口（同值拨档本就该被拒）
            with db() as c:
                c.execute(
                    "INSERT INTO settings(key, value) VALUES ('reset_window_sec', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (str(initial_sec),),
                )
        r = client.post("/api/闩/扳闩", json={"board_id": bid, "reason": "测试超时"})
        assert r.status_code == 200, r.text
        win = r.json()["window"]
        return bid, win["id"], win["frozen_sec"]

    return _open
