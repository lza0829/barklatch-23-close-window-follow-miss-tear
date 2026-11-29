from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from app.db import db
from app.services import windows as win_service
from app.services.common import emit, now_iso, row_to_dict, rows_to_list
from app.services.window_policy import PolicyError
from app.services import follow_veil

router = APIRouter(tags=["复位闩"])


class TripIn(BaseModel):
    board_id: int
    reason: str = "超时未喂"


def _setting(conn, key: str, default: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


@router.get("/闩事件")
def list_latch_events(board_id: int | None = None):
    with db() as conn:
        if board_id is None:
            rows = conn.execute("SELECT * FROM latch_events ORDER BY id DESC LIMIT 80").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM latch_events WHERE board_id=? ORDER BY id DESC LIMIT 80",
                (board_id,),
            ).fetchall()
        return rows_to_list(rows)


def _panel_trip_impl(body: TripIn):
    with db() as conn:
        b = conn.execute("SELECT * FROM boards WHERE id=?", (body.board_id,)).fetchone()
        if not b:
            raise HTTPException(404, "板不存在")
        if b["latch_state"] == "已扳闩":
            raise HTTPException(409, "已经扳闩")
        try:
            now = now_iso()
            gen = b["feed_generation"]
            conn.execute(
                "UPDATE boards SET latch_state='已扳闩' WHERE id=?",
                (body.board_id,),
            )
            cur = conn.execute(
                "INSERT INTO latch_events(board_id, action, generation, at, detail) VALUES (?,?,?,?,?)",
                (body.board_id, "扳闩", gen, now, body.reason),
            )
            # 开窗即冻结：frozen_sec、计划关窗时刻、v0 跟随格同笔落库
            win = win_service.create_reset_window(conn, body.board_id, now)
            if _setting(conn, "miss_auto_open", "1") == "1":
                conn.execute(
                    "INSERT INTO miss_ledgers(board_id, status, opened_at, detail) VALUES (?,?,?,?)",
                    (body.board_id, "待补", now, f"扳闩触发漏喂缺口：{body.reason}"),
                )
            emit(
                conn,
                "扳闩",
                f"板#{body.board_id} {body.reason}，开复位窗冻结{win['frozen_sec']}s"
                f"（策略{win['policy']}）",
                str(cur.lastrowid),
            )
            return {
                "latch": row_to_dict(
                    conn.execute("SELECT * FROM latch_events WHERE id=?", (cur.lastrowid,)).fetchone()
                ),
                "board": row_to_dict(
                    conn.execute("SELECT * FROM boards WHERE id=?", (body.board_id,)).fetchone()
                ),
                "window": row_to_dict(
                    conn.execute("SELECT * FROM reset_windows WHERE id=?", (win["window_id"],)).fetchone()
                ),
            }
        except PolicyError as exc:
            raise HTTPException(400, str(exc))


def _panel_recover_impl(body: TripIn):
    with db() as conn:
        b = conn.execute("SELECT * FROM boards WHERE id=?", (body.board_id,)).fetchone()
        if not b:
            raise HTTPException(404, "板不存在")
        if b["latch_state"] != "已扳闩":
            raise HTTPException(409, "当前未扳闩")
        now = now_iso()
        new_gen = b["feed_generation"] + 1
        # 在途窗与闩恢复同笔收束：关窗账按冻结秒结算
        settlement = win_service.settle_open_window_for_board(conn, body.board_id, now)
        conn.execute(
            "UPDATE boards SET latch_state='开闩', feed_generation=?, last_feed_at=? WHERE id=?",
            (new_gen, now, body.board_id),
        )
        cur = conn.execute(
            "INSERT INTO latch_events(board_id, action, generation, at, detail) VALUES (?,?,?,?,?)",
            (body.board_id, "恢复", new_gen, now, body.reason or "人工恢复"),
        )
        detail = f"板#{body.board_id} 世代→{new_gen}"
        if settlement:
            detail += f"，关窗账结算{settlement['settled_sec']}s"
        emit(conn, "恢复", detail, str(cur.lastrowid))
        return {
            "board": row_to_dict(
                conn.execute("SELECT * FROM boards WHERE id=?", (body.board_id,)).fetchone()
            ),
            "settlement": settlement,
        }

@router.post("/闩/扳闩")
def trip_latch(body: TripIn):
    out = _panel_trip_impl(body)
    if not isinstance(out, dict):
        return out
    if out.get("错误") or out.get("ok") is False:
        return out
    with db() as _sc:
        return follow_veil.after_action(_sc, out)

@router.post("/闩/恢复")
def recover_latch(body: TripIn):
    out = _panel_recover_impl(body)
    if not isinstance(out, dict):
        return out
    if out.get("错误") or out.get("ok") is False:
        return out
    with db() as _sc:
        return follow_veil.after_action(_sc, out)

