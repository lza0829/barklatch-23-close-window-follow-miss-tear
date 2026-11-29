"""纯领域内核测试：冻结秒 vs 现规秒，同一夹具两臂结论必须相反。"""
from __future__ import annotations

import pytest

from app.services.window_policy import (
    ACTIVE_POLICY,
    CURRENT_RULE,
    FROZEN,
    Dial,
    PolicyError,
    RuleGuardError,
    apply_dial,
    effective_sec,
    fail_close,
    guard_setting_write,
    open_window,
    replay,
    settle,
    validate_sec,
)


def make_window():
    # 同一夹具：开窗刻板规 20s
    return open_window(window_id=1, board_id=7, opened_at="2026-11-29T10:00:00+00:00", rule_sec=20)


def test_active_policy_is_frozen_globally():
    # 窗长规矩全局只贯彻一种：冻结秒
    assert ACTIVE_POLICY == FROZEN
    assert FROZEN != CURRENT_RULE


def test_open_window_freezes_sec_and_builds_v0_trace():
    win = make_window()
    assert win.frozen_sec == 20
    assert len(win.traces) == 1
    assert win.traces[0].version == 0
    assert win.traces[0].applied_sec == 20
    assert win.traces[0].changed is False


def test_two_arms_diverge_after_single_dial():
    # 开窗中拨窗长：20s -> 30s
    dial = Dial(new_sec=30, at="2026-11-29T10:05:00+00:00")
    frozen_win = make_window()
    current_win = make_window()

    t_frozen = apply_dial(frozen_win, FROZEN, dial)
    t_current = apply_dial(current_win, CURRENT_RULE, dial)

    # 两臂都留痕
    assert t_frozen.changed is False
    assert t_current.changed is True
    # 口径分叉：冻结臂不吃新秒，现规臂吃新秒
    assert effective_sec(frozen_win, FROZEN) == 20
    assert effective_sec(current_win, CURRENT_RULE) == 30
    # 冻结秒永远随行，两臂不混站
    assert t_frozen.frozen_sec == t_current.frozen_sec == 20
    assert t_frozen.applied_sec == 20 and t_current.applied_sec == 30


def test_same_fixture_settlement_conclusions_are_opposite():
    # 题面钉死：同一“开窗中拨长再关窗”夹具下，两臂关窗账结论相反
    dial = Dial(new_sec=30, at="2026-11-29T10:05:00+00:00")
    close_at = "2026-11-29T10:10:00+00:00"

    frozen_win = make_window()
    current_win = make_window()
    apply_dial(frozen_win, FROZEN, dial)
    apply_dial(current_win, CURRENT_RULE, dial)

    frozen_settled = settle(frozen_win, FROZEN, close_at)
    current_settled = settle(current_win, CURRENT_RULE, close_at)

    # 冻结臂关窗账必须按旧秒（20），现规臂必须按新秒（30）
    assert frozen_settled == 20
    assert current_settled == 30
    assert frozen_settled != current_settled
    assert frozen_win.settled_sec == 20 and current_win.settled_sec == 30


def test_double_dial_leaves_two_auditable_versions():
    # 连拨两档：20 -> 30 -> 12，跟随痕逐档可核
    win = make_window()
    d1 = Dial(new_sec=30, at="2026-11-29T10:05:00+00:00", note="拨一档")
    d2 = Dial(new_sec=12, at="2026-11-29T10:08:00+00:00", note="拨二档")
    apply_dial(win, CURRENT_RULE, d1)
    apply_dial(win, CURRENT_RULE, d2)
    versions = [t.version for t in win.traces]
    assert versions == [0, 1, 2]
    assert [t.rule_sec for t in win.traces] == [20, 30, 12]
    assert [t.applied_sec for t in win.traces] == [20, 30, 12]
    assert win.traces[-1].changed is True
    # 冻结臂连拨两档：痕在、版本前进，但生效秒恒 20
    fwin = make_window()
    apply_dial(fwin, FROZEN, d1)
    apply_dial(fwin, FROZEN, d2)
    assert [t.version for t in fwin.traces] == [0, 1, 2]
    assert all(t.applied_sec == 20 for t in fwin.traces)
    assert all(t.changed is False for t in fwin.traces[1:])


def test_fail_close_echoes_frozen_sec_and_keeps_window_open():
    # 关窗失败：冻结秒须回显，窗保持在途可再收口
    win = make_window()
    apply_dial(win, FROZEN, Dial(new_sec=30, at="2026-11-29T10:05:00+00:00"))
    echoed = fail_close(win, FROZEN, "2026-11-29T10:09:00+00:00")
    assert echoed == 20
    assert win.fail_echo_sec == 20
    assert win.status == "开窗"  # 没被关掉
    # 失败后仍可正常关窗，且仍按冻结秒
    assert settle(win, FROZEN, "2026-11-29T10:11:00+00:00") == 20
    assert win.status == "关窗"


def test_fail_close_under_current_rule_still_echoes_frozen_not_rule():
    # 现规臂关窗失败，回显的也是冻结秒（冻结秒不混站），并能同时看到现规秒
    win = make_window()
    apply_dial(win, CURRENT_RULE, Dial(new_sec=30, at="2026-11-29T10:05:00+00:00"))
    echoed = fail_close(win, CURRENT_RULE, "2026-11-29T10:09:00+00:00")
    assert echoed == 20  # 回显冻结秒，不是现规 30
    assert effective_sec(win, CURRENT_RULE) == 30  # 现规口径仍在


def test_settle_twice_rejected():
    win = make_window()
    settle(win, FROZEN, "2026-11-29T10:10:00+00:00")
    with pytest.raises(PolicyError):
        settle(win, FROZEN, "2026-11-29T10:12:00+00:00")


def test_dial_after_settle_leaves_no_trace():
    win = make_window()
    settle(win, FROZEN, "2026-11-29T10:10:00+00:00")
    assert apply_dial(win, FROZEN, Dial(99, "2026-11-29T10:11:00+00:00")) is None


def test_replay_rebuilds_traces_from_dial_stream():
    # 读侧可重放：只给冻结秒 + 拨档流水，重建两臂跟随格
    dials = [
        Dial(new_sec=30, at="t1"),
        Dial(new_sec=12, at="t2"),
    ]
    frozen_traces = replay(FROZEN, 20, dials)
    current_traces = replay(CURRENT_RULE, 20, dials)
    assert [t.applied_sec for t in frozen_traces] == [20, 20, 20]
    assert [t.applied_sec for t in current_traces] == [20, 30, 12]
    assert all(t.frozen_sec == 20 for t in frozen_traces + current_traces)


def test_validate_sec_bounds():
    assert validate_sec("30") == 30
    with pytest.raises(PolicyError):
        validate_sec(0)
    with pytest.raises(PolicyError):
        validate_sec(99999)
    with pytest.raises(PolicyError):
        validate_sec("abc")


def test_policy_key_is_write_guarded():
    # 板规旁不许弹问答：策略键写保护，运行时切不了臂
    with pytest.raises(RuleGuardError):
        guard_setting_write("window_policy")
    guard_setting_write("reset_window_sec")  # 非保护键不拦
