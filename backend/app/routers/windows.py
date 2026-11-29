from __future__ import annotations
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from app.db import db
from app.services import windows as win_service
from app.services import follow_audit
from app.services.common import row_to_dict, rows_to_list
from app.services.window_policy import FROZEN, CURRENT_RULE, PolicyError

router = APIRouter(tags=["复位窗"])


class SettleIn(BaseModel):
    note: str = ""


class ReplayIn(BaseModel):
    # 读侧重放两臂都允许：用于同夹具对拍，不改变任何在途窗状态
    policy: str = Field(default=FROZEN, pattern=f"^({FROZEN}|{CURRENT_RULE})$")


def _http(exc: PolicyError) -> HTTPException:
    msg = str(exc)
    code = 409 if "已收口" in msg or "不存在" in msg else 400
    return HTTPException(code, msg)


def _panel_windows_impl(board_id: int | None = None):
    with db() as conn:
        if board_id is None:
            rows = conn.execute("SELECT * FROM reset_windows ORDER BY id DESC LIMIT 80").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM reset_windows WHERE board_id=? ORDER BY id DESC LIMIT 80",
                (board_id,),
            ).fetchall()
        return rows_to_list(rows)


@router.get("/跟随缺口账")
def follow_gap_ledger():
    """只读跟随缺口账：在途窗跟随格完整性逐窗可核，缺口未关时 follow_aligned=false。"""
    with db() as conn:
        return follow_audit.follow_gap_snapshot(conn)


@router.get("/复位窗/{window_id}/四路同核")
def close_verdict(window_id: int):
    """关窗成功宣称的四路同核重放：回执/冻结秒/跟随格/开窗灯缺任一即 ok=false。"""
    with db() as conn:
        return follow_audit.four_way_close_verdict(conn, window_id)


@router.get("/复位窗/{window_id}")
def get_window(window_id: int):
    with db() as conn:
        row = conn.execute("SELECT * FROM reset_windows WHERE id=?", (window_id,)).fetchone()
        if not row:
            raise HTTPException(404, "复位窗不存在")
        traces = conn.execute(
            "SELECT * FROM window_follow_trace WHERE window_id=? ORDER BY version",
            (window_id,),
        ).fetchall()
        settlements = conn.execute(
            "SELECT * FROM window_settlements WHERE window_id=? ORDER BY id",
            (window_id,),
        ).fetchall()
        return {
            "窗": row_to_dict(row),
            "跟随格": rows_to_list(traces),
            "关窗账": rows_to_list(settlements),
            "四路同核": follow_audit.four_way_close_verdict(conn, window_id),
        }


@router.post("/复位窗/{window_id}/关窗")
def close_window(window_id: int, body: SettleIn):
    with db() as conn:
        try:
            return win_service.settle_window(conn, window_id, note=body.note)
        except PolicyError as exc:
            raise _http(exc)


@router.post("/复位窗/{window_id}/关窗失败")
def fail_window(window_id: int, body: SettleIn):
    """演关窗失败：窗保持在途，冻结秒必须回显（读侧可核），旁读留关窗失败痕。"""
    with db() as conn:
        try:
            return win_service.settle_window(conn, window_id, fail=True, note=body.note)
        except PolicyError as exc:
            raise _http(exc)


@router.get("/跟随格")
def list_traces(window_id: int | None = None):
    with db() as conn:
        return win_service.list_follow_traces(conn, window_id)


@router.get("/关窗账")
def list_settlements(window_id: int | None = None):
    with db() as conn:
        return win_service.list_settlements(conn, window_id)


@router.get("/拨窗长流水")
def list_dials():
    with db() as conn:
        return win_service.list_dials(conn)


@router.post("/复位窗/{window_id}/重放")
def replay_window(window_id: int, body: ReplayIn):
    """纯重放：冻结秒 + 拨档流水重建跟随格，两臂口径可对拍、不落库。"""
    with db() as conn:
        try:
            return win_service.replay_window(conn, window_id, body.policy)
        except PolicyError as exc:
            raise _http(exc)


@router.get("/复位窗")
def list_windows(board_id: int | None = None):
    # 读侧只回真实窗行；跟随缺口账走独立端点，不再有任何补色覆盖层
    return _panel_windows_impl(board_id)
