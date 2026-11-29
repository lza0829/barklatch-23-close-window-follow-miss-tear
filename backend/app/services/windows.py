"""复位窗编排服务：把纯策略内核接到 SQLite，所有写操作同笔收束。

关键不变量：
- 开窗瞬间把板规窗长冻进 reset_windows.frozen_sec，并建 v0 跟随格；
- 拨窗长（板规写）与对全部在途窗的扇出跟随在同一事务内提交，
  任一步失败整体回滚，杜绝半截脏跟随；
- 关窗账按 ACTIVE_POLICY（冻结秒）结算，关窗失败时冻结秒回显落账。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from app.services import window_policy as wp
from app.services.common import emit, now_iso
from app.services.window_policy import ACTIVE_POLICY, PolicyError


def get_setting(conn, key: str, default: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def current_reset_sec(conn) -> int:
    return wp.validate_sec(get_setting(conn, "reset_window_sec", "20"))


def _plus_secs(iso_ts: str, secs: int) -> str:
    dt = datetime.fromisoformat(iso_ts)
    return (dt + timedelta(seconds=secs)).replace(microsecond=0).isoformat()


def create_reset_window(conn, board_id: int, opened_at: str) -> dict:
    """开窗即冻结：冻结秒、计划关窗时刻、v0 跟随格同一笔落库。"""
    frozen = current_reset_sec(conn)
    closes_at = _plus_secs(opened_at, frozen)
    cur = conn.execute(
        """
        INSERT INTO reset_windows
          (board_id, status, opened_at, closes_at, forbid_write,
           frozen_sec, follow_version, policy)
        VALUES (?, '开窗', ?, ?, 1, ?, 0, ?)
        """,
        (board_id, opened_at, closes_at, frozen, ACTIVE_POLICY),
    )
    window_id = cur.lastrowid
    conn.execute(
        """
        INSERT INTO window_follow_trace
          (window_id, board_id, version, policy, applied_sec, frozen_sec,
           rule_sec, changed, at, note)
        VALUES (?, ?, 0, ?, ?, ?, ?, 0, ?, '开窗建档，冻结窗长')
        """,
        (window_id, board_id, ACTIVE_POLICY, frozen, frozen, frozen, opened_at),
    )
    return {
        "window_id": window_id,
        "frozen_sec": frozen,
        "closes_at": closes_at,
        "policy": ACTIVE_POLICY,
    }


def _load_window(conn, window_id: int) -> wp.Window:
    row = conn.execute("SELECT * FROM reset_windows WHERE id=?", (window_id,)).fetchone()
    if not row:
        raise PolicyError(f"复位窗#{window_id} 不存在")
    win = wp.Window(
        id=row["id"],
        board_id=row["board_id"],
        opened_at=row["opened_at"],
        frozen_sec=row["frozen_sec"],
        status=row["status"],
        follow_version=row["follow_version"],
        settled_sec=row["settled_sec"],
        settled_at=row["settled_at"],
        settle_result=row["settle_result"],
        fail_echo_sec=row["fail_echo_sec"],
    )
    for t in conn.execute(
        "SELECT * FROM window_follow_trace WHERE window_id=? ORDER BY version",
        (window_id,),
    ).fetchall():
        win.traces.append(
            wp.FollowTrace(
                window_id=t["window_id"],
                version=t["version"],
                policy=t["policy"],
                applied_sec=t["applied_sec"],
                frozen_sec=t["frozen_sec"],
                rule_sec=t["rule_sec"],
                changed=bool(t["changed"]),
                at=t["at"],
                note=t["note"] or "",
            )
        )
    return win


def _persist_trace(conn, trace: wp.FollowTrace, board_id: int) -> None:
    conn.execute(
        """
        INSERT INTO window_follow_trace
          (window_id, board_id, version, policy, applied_sec, frozen_sec,
           rule_sec, changed, at, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            trace.window_id,
            board_id,
            trace.version,
            trace.policy,
            trace.applied_sec,
            trace.frozen_sec,
            trace.rule_sec,
            1 if trace.changed else 0,
            trace.at,
            trace.note,
        ),
    )


def dial_reset_sec(conn, new_sec, note: str = "", at: str | None = None) -> dict:
    """拨窗长：板规改写 + 全在途窗扇出跟随，同笔收束。

    冻结臂下在途窗只留“不跟随”痕，生效秒恒为冻结秒；
    本函数同样可在测试中以 CURRENT_RULE 对拍，生产路径恒传 ACTIVE_POLICY。
    """
    at = at or now_iso()
    sec = wp.validate_sec(new_sec)
    old_sec = current_reset_sec(conn)
    if sec == old_sec:
        raise PolicyError(f"新窗长{sec}s与现规相同，无档可拨")

    conn.execute(
        "UPDATE settings SET value=? WHERE key='reset_window_sec'",
        (str(sec),),
    )
    dial_cur = conn.execute(
        "INSERT INTO sec_dial_log(old_sec, new_sec, at, note) VALUES (?,?,?,?)",
        (old_sec, sec, at, note or "人工拨窗长"),
    )
    dial = wp.Dial(new_sec=sec, at=at, note=note)

    open_rows = conn.execute(
        "SELECT id FROM reset_windows WHERE status='开窗' ORDER BY id"
    ).fetchall()
    affected = []
    for r in open_rows:
        win = _load_window(conn, r["id"])
        trace = wp.apply_dial(win, ACTIVE_POLICY, dial)
        if trace is None:
            continue
        conn.execute(
            "UPDATE reset_windows SET follow_version=? WHERE id=?",
            (win.follow_version, win.id),
        )
        _persist_trace(conn, trace, win.board_id)
        affected.append(
            {
                "window_id": win.id,
                "board_id": win.board_id,
                "version": trace.version,
                "frozen_sec": trace.frozen_sec,
                "applied_sec": trace.applied_sec,
                "changed": trace.changed,
            }
        )

    emit(
        conn,
        "拨窗长",
        f"窗长 {old_sec}s->{sec}s；在途窗{len(affected)}扇按策略【{ACTIVE_POLICY}】留跟随痕",
        str(dial_cur.lastrowid),
    )
    return {
        "dial_id": dial_cur.lastrowid,
        "old_sec": old_sec,
        "new_sec": sec,
        "policy": ACTIVE_POLICY,
        "affected": affected,
    }


def _witnessed_dials(conn, window_id: int) -> list[wp.Dial]:
    """本窗亲眼见到的板规秒序列（策略无关事实），取自它自己的跟随格 v1..vn。

    跟随格里的 rule_sec 记录的是“那一刻板规是几秒”，不随臂变化；
    两臂都只从这条事实流重推生效秒，杜绝读对侧臂 applied_sec 的混站。
    """
    rows = conn.execute(
        "SELECT rule_sec, at, note FROM window_follow_trace "
        "WHERE window_id=? AND version > 0 ORDER BY version",
        (window_id,),
    ).fetchall()
    return [wp.Dial(new_sec=r["rule_sec"], at=r["at"], note=r["note"] or "") for r in rows]


def _would_settle_sec(conn, win_row, policy: wp.PolicyName) -> int:
    dials = _witnessed_dials(conn, win_row["id"])
    replayed = wp.replay(policy, win_row["frozen_sec"], dials)
    return replayed[-1].applied_sec


def settle_window(
    conn,
    window_id: int,
    *,
    fail: bool = False,
    at: str | None = None,
    note: str = "",
    policy: wp.PolicyName | None = None,
) -> dict:
    """关窗收口：成功走关窗账，失败则冻结秒回显，窗保持在途。

    结算秒由纯内核从“冻结秒 + 本窗见到的板规秒流”按所选臂重放推出，
    不读任何一侧臂写下的 applied_sec，保证冻结秒与现规秒不混站。
    policy 仅测试对拍可显式传 CURRENT_RULE；生产路径恒为 ACTIVE_POLICY。
    """
    at = at or now_iso()
    chosen = policy or ACTIVE_POLICY
    win_row = conn.execute(
        "SELECT * FROM reset_windows WHERE id=?", (window_id,)
    ).fetchone()
    if not win_row:
        raise PolicyError(f"复位窗#{window_id} 不存在")
    if win_row["status"] != "开窗":
        raise wp.SettlementError(f"窗#{window_id} 已收口，拒绝重复关窗")
    rule_sec = current_reset_sec(conn)
    frozen_sec = win_row["frozen_sec"]

    if fail:
        # 关窗失败：冻结秒必须回显，与臂无关；窗保持在途
        echoed = frozen_sec
        conn.execute(
            "UPDATE reset_windows SET settle_result='失败', fail_echo_sec=? WHERE id=?",
            (echoed, window_id),
        )
        conn.execute(
            """
            INSERT INTO window_settlements
              (window_id, board_id, policy, result, settled_sec, frozen_sec,
               rule_sec_at_close, fail_echo_sec, at, note)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                window_id,
                win_row["board_id"],
                chosen,
                "失败",
                None,
                frozen_sec,
                rule_sec,
                echoed,
                at,
                note or "关窗失败，冻结秒回显",
            ),
        )
        emit(
            conn,
            "关窗失败",
            f"窗#{window_id} 关窗失败，冻结秒回显={echoed}s，窗保持在途",
            str(window_id),
        )
        return {
            "window_id": window_id,
            "result": "失败",
            "policy": chosen,
            "frozen_sec": frozen_sec,
            "fail_echo_sec": echoed,
            "rule_sec": rule_sec,
        }

    settled = _would_settle_sec(conn, win_row, chosen)
    traces = conn.execute(
        "SELECT COALESCE(MAX(version),0) AS v FROM window_follow_trace WHERE window_id=?",
        (window_id,),
    ).fetchone()["v"]
    conn.execute(
        """
        UPDATE reset_windows
        SET status='关窗', closes_at=?, settled_sec=?, settled_at=?,
            settle_result='成功', follow_version=?
        WHERE id=?
        """,
        (at, settled, at, traces, window_id),
    )
    conn.execute(
        """
        INSERT INTO window_settlements
          (window_id, board_id, policy, result, settled_sec, frozen_sec,
           rule_sec_at_close, fail_echo_sec, at, note)
        VALUES (?,?,?,?,?,?,?,?,?,?)
        """,
        (
            window_id,
            win_row["board_id"],
            chosen,
            "成功",
            settled,
            frozen_sec,
            rule_sec,
            None,
            at,
            note or "正常关窗",
        ),
    )
    emit(
        conn,
        "关窗",
        f"窗#{window_id} 关窗账按【{chosen}】结算={settled}s"
        f"（冻结{frozen_sec}s/关窗刻现规{rule_sec}s）",
        str(window_id),
    )
    return {
        "window_id": window_id,
        "result": "成功",
        "policy": chosen,
        "frozen_sec": frozen_sec,
        "settled_sec": settled,
        "rule_sec": rule_sec,
    }


def settle_open_window_for_board(conn, board_id: int, at: str) -> dict | None:
    """恢复闩时把该板在途窗同笔收口（成功路径）。"""
    row = conn.execute(
        "SELECT id FROM reset_windows WHERE board_id=? AND status='开窗' ORDER BY id DESC LIMIT 1",
        (board_id,),
    ).fetchone()
    if not row:
        return None
    return settle_window(conn, row["id"], at=at, note="恢复开闩联动关窗")


def list_follow_traces(conn, window_id: int | None = None) -> list[dict]:
    if window_id is None:
        rows = conn.execute(
            "SELECT * FROM window_follow_trace ORDER BY id DESC LIMIT 200"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM window_follow_trace WHERE window_id=? ORDER BY version",
            (window_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def list_settlements(conn, window_id: int | None = None) -> list[dict]:
    if window_id is None:
        rows = conn.execute(
            "SELECT * FROM window_settlements ORDER BY id DESC LIMIT 200"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM window_settlements WHERE window_id=? ORDER BY id",
            (window_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def list_dials(conn) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute("SELECT * FROM sec_dial_log ORDER BY id DESC LIMIT 200").fetchall()
    ]


def replay_window(conn, window_id: int, policy: str) -> dict:
    """读侧重放：取窗的冻结秒与它亲眼见到的板规秒流，用纯内核重建跟随格。

    重放只依赖与策略无关的事实（冻结秒 + 本窗 rule_sec 序列），
    不读任何臂写下的 applied_sec，两臂可独立重放、对拍，且不落库。
    """
    if policy not in wp.POLICIES:
        raise PolicyError(f"重放策略须为 {wp.POLICIES} 之一，收到：{policy!r}")
    win_row = conn.execute(
        "SELECT * FROM reset_windows WHERE id=?", (window_id,)
    ).fetchone()
    if not win_row:
        raise PolicyError(f"复位窗#{window_id} 不存在")
    dials = _witnessed_dials(conn, window_id)
    traces = wp.replay(policy, win_row["frozen_sec"], dials)
    return {
        "window_id": window_id,
        "policy": policy,
        "frozen_sec": win_row["frozen_sec"],
        "dials": [{"new_sec": d.new_sec, "at": d.at} for d in dials],
        "replayed_traces": [
            {
                "version": t.version,
                "applied_sec": t.applied_sec,
                "frozen_sec": t.frozen_sec,
                "rule_sec": t.rule_sec,
                "changed": t.changed,
                "at": t.at,
                "note": t.note,
            }
            for t in traces
        ],
        "would_settle_sec": traces[-1].applied_sec,
    }
