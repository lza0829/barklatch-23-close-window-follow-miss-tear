"""跟随缺口审计：把「关窗成功宣称必须四路可重放」变成可执行的只读核对。

本模块不写任何业务状态，只从与策略无关的事实重推：
- 冻结秒（reset_windows.frozen_sec，开窗灯/窗内冻结戳）；
- 跟随格（window_follow_trace，对读跟随格）；
- 拨窗长流水（sec_dial_log，板规拨杆事实流）；
- 关窗账（window_settlements）与事件旁读（events）。

臂一口径（见 docs/关窗假绿收口决策.md）：
- 在途窗跟随格存在任何完整性缺口，即计入 follow_gap，对读屏不得画成已跟随齐；
- 关窗成功宣称须过四路同核，缺任一侧或互相对不上，整笔不认成功。
"""
from __future__ import annotations

from app.services import window_policy as wp
from app.services.window_policy import ACTIVE_POLICY, FROZEN


def _window_rows(conn):
    return conn.execute("SELECT * FROM reset_windows ORDER BY id").fetchall()


def _traces(conn, window_id: int):
    return conn.execute(
        "SELECT * FROM window_follow_trace WHERE window_id=? ORDER BY version",
        (window_id,),
    ).fetchall()


def _dial_stream(conn):
    return conn.execute(
        "SELECT old_sec, new_sec, at, note FROM sec_dial_log ORDER BY id"
    ).fetchall()


def audit_window(conn, win_row, policy: str = FROZEN) -> dict:
    """审计单扇窗的跟随缺口。返回窗号、状态与缺口明细（无缺口时 gaps 为空）。

    生产路径恒传冻结秒：applied 必须恒等于冻结秒、changed 恒 false。
    现规秒仅用于同夹具对拍（其 applied 允许吃新秒），不套冻结臂的 applied 口径。
    """
    wid = win_row["id"]
    frozen = win_row["frozen_sec"]
    traces = _traces(conn, wid)
    gaps: list[str] = []

    if not traces:
        gaps.append("跟随格整体缺失（关窗已绿而跟随空，整笔不认）")
        return {
            "window_id": wid,
            "board_id": win_row["board_id"],
            "status": win_row["status"],
            "frozen_sec": frozen,
            "gaps": gaps,
            "has_gap": True,
        }

    versions = [t["version"] for t in traces]
    if versions[0] != 0 or versions != list(range(len(versions))):
        gaps.append(f"跟随版本不连续或未从 v0 建档：{versions}")

    v0 = traces[0]
    if v0["rule_sec"] != frozen or v0["applied_sec"] != frozen or v0["frozen_sec"] != frozen:
        gaps.append(
            f"v0 建档未冻结开窗秒：rule={v0['rule_sec']} applied={v0['applied_sec']} frozen={frozen}"
        )

    for t in traces:
        if t["frozen_sec"] != frozen:
            gaps.append(f"v{t['version']} 冻结秒随行被篡改：{t['frozen_sec']}≠{frozen}")
        # 跟随格由生产冻结臂落库：任何一档的生效秒都必须仍是冻结秒
        if t["applied_sec"] != frozen:
            gaps.append(
                f"v{t['version']} 生效秒被偷改：applied={t['applied_sec']}≠冻结{frozen}"
            )
        if t["policy"] != ACTIVE_POLICY:
            gaps.append(f"v{t['version']} 策略混站：{t['policy']}≠{ACTIVE_POLICY}")

    if policy == FROZEN:
        # 冻结臂下 changed 必须恒为 0（拨档留痕但不改生效秒）
        for t in traces[1:]:
            if bool(t["changed"]):
                gaps.append(f"v{t['version']} 冻结臂误标 changed=true（在途窗被画成吃新秒）")

    # 跟随格 rule_sec 必须在全局拨窗长流水中有据（旁读偷改新秒无痕在此露馅）。
    # 注意：全局流水含其他窗存活期内的档，逐窗只核「本窗亲眼见到的每一档都真实发生过」，
    # 不要求与全局序列全等——序列口径由纯内核重放（applied 逐行一致）独立兜底。
    witnessed = [wp.Dial(new_sec=t["rule_sec"], at=t["at"], note=t["note"] or "")
                 for t in traces[1:]]
    if witnessed:
        dial_secs = [d["new_sec"] for d in _dial_stream(conn)]
        for d in witnessed:
            if d.new_sec not in dial_secs:
                gaps.append(
                    f"跟随格 rule_sec={d.new_sec} 在拨窗长流水中无对应档（旁读偷改无痕）"
                )
        # 纯内核重放：按所核臂重放出的 applied 序列必须与落库跟随格逐行一致
        replayed = wp.replay(policy, frozen, witnessed)
        replayed_applied = [t.applied_sec for t in replayed]
        stored_applied = [t["applied_sec"] for t in traces]
        if replayed_applied != stored_applied and policy == FROZEN:
            # 现规臂下落库的是冻结臂痕迹，本就该不同，只对冻结臂做逐行一致硬核
            gaps.append(
                f"重放跟随格与落库不一致：重放{replayed_applied}≠落库{stored_applied}"
            )

    return {
        "window_id": wid,
        "board_id": win_row["board_id"],
        "status": win_row["status"],
        "frozen_sec": frozen,
        "follow_version": versions[-1] if versions else None,
        "gaps": gaps,
        "has_gap": bool(gaps),
    }


def follow_gap_snapshot(conn, policy: str = FROZEN) -> dict:
    """全量跟随缺口账：缺口数、是否齐、逐窗明细（在途与已关窗分开列）。"""
    audits = [audit_window(conn, w, policy) for w in _window_rows(conn)]
    open_audits = [a for a in audits if a["status"] == "开窗"]
    closed_audits = [a for a in audits if a["status"] != "开窗"]
    open_gaps = [a for a in open_audits if a["has_gap"]]
    closed_gaps = [a for a in closed_audits if a["has_gap"]]
    return {
        "钉死策略": ACTIVE_POLICY,
        "follow_gap": len(open_gaps),
        "follow_aligned": len(open_gaps) == 0,
        "在途窗数": len(open_audits),
        "在途缺口窗": open_gaps,
        "已关窗缺口": closed_gaps,
        "逐窗审计": audits,
    }


def four_way_close_verdict(conn, window_id: int, policy: str = FROZEN) -> dict:
    """关窗成功宣称的四路同核：回执/冻结秒/跟随格/开窗灯 + 关窗账/事件旁读。

    任一侧缺失或互相矛盾 -> ok=False 且列出缺口；调用方据此不得发出成功绿。
    """
    win = conn.execute("SELECT * FROM reset_windows WHERE id=?", (window_id,)).fetchone()
    if win is None:
        return {"ok": False, "window_id": window_id, "缺口": ["复位窗不存在"]}

    audit = audit_window(conn, win, policy)
    checks: list[str] = []
    blockers: list[str] = list(audit["gaps"])

    traces = _traces(conn, window_id)
    settlements = conn.execute(
        "SELECT * FROM window_settlements WHERE window_id=? ORDER BY id",
        (window_id,),
    ).fetchall()
    success_ledger = [s for s in settlements if s["result"] == "成功"]
    events = conn.execute(
        "SELECT * FROM events WHERE ref=? ORDER BY id", (str(window_id),)
    ).fetchall()

    # 第一路：关窗钮回执——窗状态与成功关窗账
    if win["status"] != "关窗":
        blockers.append(f"窗状态仍为 {win['status']}，无关窗成功可宣称")
    else:
        checks.append("窗状态=关窗")
    if not success_ledger:
        blockers.append("缺成功关窗账（window_settlements 无成功行）")
    else:
        ledger = success_ledger[-1]
        checks.append("关窗账成功行在账")
        # 第二路：冻结秒——关窗账冻结秒须与窗内冻结戳、v0 一致
        if ledger["frozen_sec"] != win["frozen_sec"]:
            blockers.append(
                f"关窗账冻结秒 {ledger['frozen_sec']}≠窗内冻结 {win['frozen_sec']}"
            )
        else:
            checks.append("关窗账冻结秒=窗内冻结秒")
        # 关窗账结算秒：冻结臂必须等于冻结秒；现规臂按重放生效秒，与冻结秒分栏不混站
        if policy == FROZEN and ledger["settled_sec"] != win["frozen_sec"]:
            blockers.append(
                f"冻结臂关窗账结算秒 {ledger['settled_sec']}≠冻结秒 {win['frozen_sec']}"
            )
        elif ledger["settled_sec"] is None:
            blockers.append("成功关窗账缺结算秒")
        else:
            checks.append(f"结算秒={ledger['settled_sec']}（{policy}口径）")

    # 第三路：跟随格同屏可核（v0..vn 完整，且终版与窗上 follow_version 对齐）
    if traces:
        if win["follow_version"] != traces[-1]["version"]:
            blockers.append(
                f"窗 follow_version={win['follow_version']}≠跟随格终版 v{traces[-1]['version']}"
            )
        else:
            checks.append("窗版本号=跟随格终版")
    # 第四路：事件旁读——关窗事件不得被撕除
    close_events = [e for e in events if e["kind"] == "关窗"]
    if not close_events:
        blockers.append("事件旁读缺关窗行（旁读被撕或无痕）")
    else:
        checks.append("事件旁读关窗行在档")

    # 板卡开窗旁读只作提示、不作关窗阻断：直接关窗端点合法地不联动板闩
    # （闩恢复联动关窗才会同时翻闩态），板闩态与窗态允许在该路径下短暂分离。
    board = conn.execute(
        "SELECT latch_state FROM boards WHERE id=?", (win["board_id"],)
    ).fetchone()
    if board is not None:
        checks.append(f"板卡旁读闩态={board['latch_state']}（直接关窗不联动闩，仅提示）")

    return {
        "ok": not blockers,
        "window_id": window_id,
        "四路同核": not blockers,
        "已过核对": checks,
        "缺口": blockers,
        "frozen_sec": win["frozen_sec"],
        "follow_version": win["follow_version"],
        "trace_versions": [t["version"] for t in traces],
    }
