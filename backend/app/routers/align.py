from __future__ import annotations
from fastapi import APIRouter
from app.db import db
from app.services import windows as win_service
from app.services import follow_audit
from app.services.window_policy import ACTIVE_POLICY
from app.services.common import row_to_dict, rows_to_list

router = APIRouter(tags=["对读屏"])


def _panel_align_impl():
    with db() as conn:
        boards = rows_to_list(conn.execute("SELECT * FROM boards ORDER BY id").fetchall())
        open_windows = rows_to_list(
            conn.execute("SELECT * FROM reset_windows WHERE status='开窗' ORDER BY id").fetchall()
        )
        open_miss = rows_to_list(
            conn.execute("SELECT * FROM miss_ledgers WHERE status='待补' ORDER BY id").fetchall()
        )
        recent_feeds = rows_to_list(
            conn.execute("SELECT * FROM feed_ticks ORDER BY id DESC LIMIT 12").fetchall()
        )
        recent_writes = rows_to_list(
            conn.execute("SELECT * FROM write_attempts ORDER BY id DESC LIMIT 12").fetchall()
        )
        # 四路对齐：板规 / 复位窗（含跟随格、关窗账）/ 对读屏 / 事件旁读
        traces = rows_to_list(
            conn.execute(
                "SELECT * FROM window_follow_trace ORDER BY id DESC LIMIT 30"
            ).fetchall()
        )
        settlements = rows_to_list(
            conn.execute(
                "SELECT * FROM window_settlements ORDER BY id DESC LIMIT 30"
            ).fetchall()
        )
        dials = win_service.list_dials(conn)
        recent_events = rows_to_list(
            conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 20").fetchall()
        )
        gap = follow_audit.follow_gap_snapshot(conn)
        return {
            "钉死策略": ACTIVE_POLICY,
            "板规窗长秒": win_service.current_reset_sec(conn),
            "板卡投影": boards,
            "开窗投影": open_windows,
            "待补漏喂": open_miss,
            "近节拍": recent_feeds,
            "近写口": recent_writes,
            "跟随格": traces,
            "关窗账": settlements,
            "拨窗长流水": dials,
            "事件旁读": recent_events,
            # 跟随缺口账同屏：缺口未关时 follow_aligned=false，不装齐
            "跟随缺口账": gap,
            "follow_gap": gap["follow_gap"],
            "follow_aligned": gap["follow_aligned"],
        }


@router.get("/对读/板/{board_id}")
def align_board(board_id: int):
    with db() as conn:
        board = row_to_dict(conn.execute("SELECT * FROM boards WHERE id=?", (board_id,)).fetchone())
        win = row_to_dict(
            conn.execute(
                "SELECT * FROM reset_windows WHERE board_id=? ORDER BY id DESC LIMIT 1",
                (board_id,),
            ).fetchone()
        )
        miss = row_to_dict(
            conn.execute(
                "SELECT * FROM miss_ledgers WHERE board_id=? ORDER BY id DESC LIMIT 1",
                (board_id,),
            ).fetchone()
        )
        last_feed = row_to_dict(
            conn.execute(
                "SELECT * FROM feed_ticks WHERE board_id=? ORDER BY id DESC LIMIT 1",
                (board_id,),
            ).fetchone()
        )
        traces = rows_to_list(
            conn.execute(
                "SELECT * FROM window_follow_trace WHERE board_id=? ORDER BY version DESC LIMIT 10",
                (board_id,),
            ).fetchall()
        )
        return {
            "钉死策略": ACTIVE_POLICY,
            "板": board,
            "最近复位窗": win,
            "最近漏喂": miss,
            "最近节拍": last_feed,
            "跟随格": traces,
        }


@router.get("/对读")
def align_snapshot():
    # 只回真实四路证据 + 跟随缺口账；任何覆盖层不得补色或撕除事件
    return _panel_align_impl()
