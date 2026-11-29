"""API 端到端矩阵：开窗中拨窗长、先拨再关、并发、半截脏跟随回滚、失败回显、连拨两档、重放。"""
from __future__ import annotations

import threading

import pytest

from app.db import db
from app.services import windows as win_service
from app.services.window_policy import CURRENT_RULE, FROZEN


# ---------- 开窗即冻结 ----------

def test_open_window_freezes_board_rule_sec(client, open_latched_window):
    bid, wid, frozen = open_latched_window(initial_sec=20)
    assert frozen == 20
    r = client.get(f"/api/复位窗/{wid}")
    body = r.json()
    assert body["窗"]["frozen_sec"] == 20
    assert body["窗"]["policy"] == FROZEN
    # v0 跟随格建档
    assert body["跟随格"][0]["version"] == 0
    assert body["跟随格"][0]["applied_sec"] == 20
    assert body["跟随格"][0]["changed"] in (0, False)


# ---------- 开窗中拨窗长：冻结臂不跟随，但留痕 ----------

def test_dial_during_open_window_frozen_arm_keeps_old_sec(client, open_latched_window):
    bid, wid, frozen = open_latched_window(initial_sec=20)
    r = client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    assert r.status_code == 200, r.text
    outcome = r.json()
    assert outcome["policy"] == FROZEN
    hit = next(a for a in outcome["affected"] if a["window_id"] == wid)
    assert hit["frozen_sec"] == 20
    assert hit["applied_sec"] == 20       # 不吃新秒
    assert hit["changed"] in (0, False)

    detail = client.get(f"/api/复位窗/{wid}").json()
    versions = [t["version"] for t in detail["跟随格"]]
    assert versions == [0, 1]
    assert all(t["applied_sec"] == 20 for t in detail["跟随格"])
    # 板规已是新秒，界面数字与在途冻结秒同时可见、互不偷改
    assert client.get("/api/板规/策略").json()["reset_window_sec"] == 30
    assert detail["窗"]["frozen_sec"] == 20


# ---------- 先拨再关：关窗账按旧秒（冻结臂生产结论） ----------

def test_settle_after_dial_uses_frozen_old_sec(client, open_latched_window):
    bid, wid, frozen = open_latched_window(initial_sec=20)
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    r = client.post(f"/api/复位窗/{wid}/关窗", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["policy"] == FROZEN
    assert body["frozen_sec"] == 20
    assert body["settled_sec"] == 20       # 必须按旧秒
    assert body["rule_sec"] == 30          # 关窗刻现规是新秒，二者不混站

    ledger = client.get("/api/关窗账", params={"window_id": wid}).json()
    assert ledger[-1]["settled_sec"] == 20
    win = client.get(f"/api/复位窗/{wid}").json()["窗"]
    assert win["status"] == "关窗" and win["settled_sec"] == 20


# ---------- 同一夹具，现规臂对拍：关窗账必须按新秒（结论相反） ----------

def test_current_rule_arm_settles_new_sec_under_same_fixture(client, open_latched_window):
    bid, wid, frozen = open_latched_window(initial_sec=20)
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    # 生产 HTTP 口没有切臂入口；现规臂仅经服务层在同夹具下对拍
    with db() as conn:
        outcome = win_service.settle_window(conn, wid, policy=CURRENT_RULE)
    assert outcome["frozen_sec"] == 20
    assert outcome["settled_sec"] == 30    # 与冻结臂的 20 相反
    assert outcome["policy"] == CURRENT_RULE


def test_two_arms_opposite_conclusions_same_fixture(client, open_latched_window):
    # 题面硬要求：两臂分开验，结论相反
    results = {}
    for policy in (FROZEN, CURRENT_RULE):
        bid, wid, _ = open_latched_window(initial_sec=20)
        client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
        with db() as conn:
            if policy == FROZEN:
                r = win_service.settle_window(conn, wid, policy=FROZEN)
            else:
                r = win_service.settle_window(conn, wid, policy=CURRENT_RULE)
        results[policy] = r["settled_sec"]
    assert results[FROZEN] == 20
    assert results[CURRENT_RULE] == 30
    assert results[FROZEN] != results[CURRENT_RULE]


# ---------- 板规写保护：策略键不可写，板规旁不弹问答 ----------

def test_window_policy_key_is_write_protected(client):
    r = client.post("/api/板规", json={"key": "window_policy", "value": "现规秒"})
    assert r.status_code == 409
    assert "写保护" in r.json()["detail"]
    meta = client.get("/api/板规/策略").json()
    assert meta["active_policy"] == FROZEN
    assert "window_policy" in meta["protected_keys"]


def test_dial_rejects_non_numeric_and_unchanged(client, open_latched_window):
    open_latched_window(initial_sec=20)
    bad = client.post("/api/板规", json={"key": "reset_window_sec", "value": "abc"})
    assert bad.status_code == 400
    same = client.post("/api/板规", json={"key": "reset_window_sec", "value": "20"})
    # 同值无档可拨
    assert same.status_code == 400


# ---------- 关窗失败：冻结秒回显，窗保持在途 ----------

def test_fail_close_echoes_frozen_sec(client, open_latched_window):
    bid, wid, frozen = open_latched_window(initial_sec=20)
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    r = client.post(f"/api/复位窗/{wid}/关窗失败", json={"note": "演练失败"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["result"] == "失败"
    assert body["fail_echo_sec"] == 20     # 回显冻结秒，不是现规 30
    assert body["frozen_sec"] == 20
    win = client.get(f"/api/复位窗/{wid}").json()["窗"]
    assert win["status"] == "开窗"          # 仍在途
    assert win["fail_echo_sec"] == 20
    # 失败账留痕，随后仍可正常关窗且按冻结秒
    ledger = client.get("/api/关窗账", params={"window_id": wid}).json()
    assert any(x["result"] == "失败" and x["fail_echo_sec"] == 20 for x in ledger)
    ok = client.post(f"/api/复位窗/{wid}/关窗", json={})
    assert ok.json()["settled_sec"] == 20


# ---------- 连拨两档：跟随痕逐档可核 ----------

def test_double_dial_trace_versions(client, open_latched_window):
    bid, wid, frozen = open_latched_window(initial_sec=20)
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "12"})
    detail = client.get(f"/api/复位窗/{wid}").json()
    traces = detail["跟随格"]
    assert [t["version"] for t in traces] == [0, 1, 2]
    assert [t["rule_sec"] for t in traces] == [20, 30, 12]
    # 冻结臂：生效秒恒 20，changed 全 false
    assert all(t["applied_sec"] == 20 for t in traces)
    assert all(t["changed"] in (0, False) for t in traces[1:])
    dials = client.get("/api/拨窗长流水").json()
    assert dials[1]["new_sec"] == 30 and dials[0]["new_sec"] == 12  # 倒序


# ---------- 读侧重放：两臂均可重放且不落库 ----------

def test_replay_endpoint_both_arms(client, open_latched_window):
    bid, wid, frozen = open_latched_window(initial_sec=20)
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "12"})

    rf = client.post(f"/api/复位窗/{wid}/重放", json={"policy": FROZEN}).json()
    rc = client.post(f"/api/复位窗/{wid}/重放", json={"policy": CURRENT_RULE}).json()
    assert [t["applied_sec"] for t in rf["replayed_traces"]] == [20, 20, 20]
    assert [t["applied_sec"] for t in rc["replayed_traces"]] == [20, 30, 12]
    assert rf["would_settle_sec"] == 20 and rc["would_settle_sec"] == 12
    # 重放不改窗状态
    assert client.get(f"/api/复位窗/{wid}").json()["窗"]["status"] == "开窗"


# ---------- 四路对齐：板规 / 复位窗 / 对读屏 / 事件旁读 ----------

def test_align_snapshot_four_way_consistency(client, open_latched_window):
    bid, wid, frozen = open_latched_window(initial_sec=20)
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    snap = client.get("/api/对读").json()
    assert snap["钉死策略"] == FROZEN
    assert snap["板规窗长秒"] == 30
    open_ids = {w["id"] for w in snap["开窗投影"]}
    assert wid in open_ids
    trace_windows = {t["window_id"] for t in snap["跟随格"]}
    assert wid in trace_windows
    # 事件旁读里能找到拨窗长事件
    assert any("拨窗长" in e["kind"] for e in snap["事件旁读"])
    # 板级对读带跟随格
    board_view = client.get(f"/api/对读/板/{bid}").json()
    assert board_view["钉死策略"] == FROZEN
    assert any(t["window_id"] == wid for t in board_view["跟随格"])


# ---------- 恢复闩联动：在途窗同笔按冻结秒收口 ----------

def test_recover_latch_settles_open_window_frozen(client, open_latched_window):
    bid, wid, frozen = open_latched_window(initial_sec=20)
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    r = client.post("/api/闩/恢复", json={"board_id": bid, "reason": "人工恢复"})
    assert r.status_code == 200, r.text
    settlement = r.json()["settlement"]
    assert settlement["settled_sec"] == 20
    win = client.get(f"/api/复位窗/{wid}").json()["窗"]
    assert win["status"] == "关窗"


# ---------- 并发：拨档与关窗叠发，只可能落成一种完整结果，无脏跟随 ----------

def test_concurrent_dial_and_close_no_dirty_follow(client, open_latched_window):
    import sqlite3

    from app.db import db as db_cm
    from app.services import windows as svc

    # 真实语义：拨档是全局板规写，会扇出到当时所有在途窗。
    # 一轮开 5 扇冻结 20s 的在途窗，让一次全局拨档与 5 个关窗在同一刻叠发。
    wids = []
    for _ in range(5):
        _, wid, _ = open_latched_window(initial_sec=20)
        wids.append(wid)
    target = 45
    barrier = threading.Barrier(len(wids) + 1)
    outcomes: list[dict] = []

    def dial():
        barrier.wait()
        try:
            with db_cm() as conn:
                svc.dial_reset_sec(conn, target, note="并发拨档")
            outcomes.append({"op": "dial", "ok": True})
        except (sqlite3.OperationalError, Exception) as exc:  # 抢锁失败者允许报错，但不许半截写
            outcomes.append({"op": "dial", "ok": False, "err": str(exc)})

    def close(wid: int):
        barrier.wait()
        try:
            with db_cm() as conn:
                svc.settle_window(conn, wid)
            outcomes.append({"op": "close", "wid": wid, "ok": True})
        except Exception as exc:
            outcomes.append({"op": "close", "wid": wid, "ok": False, "err": str(exc)})

    threads = [threading.Thread(target=dial)]
    threads += [threading.Thread(target=close, args=(wid,)) for wid in wids]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    dial_ok = any(o["op"] == "dial" and o["ok"] for o in outcomes)
    for wid in wids:
        detail = client.get(f"/api/复位窗/{wid}").json()
        win, traces = detail["窗"], detail["跟随格"]
        versions = [t["version"] for t in traces]
        assert versions == list(range(len(versions)))  # 版本连续无洞：无半截脏跟随
        for t in traces:
            # 冻结臂下无论谁先，跟随格生效秒恒为冻结 20
            assert t["applied_sec"] == 20
            assert t["frozen_sec"] == 20
        if win["status"] == "关窗":
            assert win["settled_sec"] == 20  # 关窗账只能是冻结秒
            ledger = client.get("/api/关窗账", params={"window_id": wid}).json()
            assert all(x["settled_sec"] in (None, 20) for x in ledger)
        else:
            # 仍在途：若拨档先提交，必有完整 v1 一行；否则只有 v0
            assert win["follow_version"] in (0, 1)

    # 全局板规要么仍是 20（拨档抢锁失败），要么恰好 45（拨档整体成功一次）
    rule_now = client.get("/api/板规/策略").json()["reset_window_sec"]
    assert rule_now in (20, target)
    dial_logs = client.get("/api/拨窗长流水").json()
    hits = [d for d in dial_logs if d["new_sec"] == target]
    assert len(hits) <= 1  # 拨档要么没成，要么完整成一笔，绝不重复/半截
    if dial_ok:
        assert rule_now == target and len(hits) == 1


# ---------- 半截脏跟随回滚：扇出途中故障，板规与跟随格整体回滚 ----------

def test_dial_atomic_rollback_on_mid_fanout_failure(client, open_latched_window, monkeypatch):
    bid, wid, frozen = open_latched_window(initial_sec=20)
    before_rule = client.get("/api/板规/策略").json()["reset_window_sec"]

    calls = {"n": 0}
    real_persist = win_service._persist_trace

    def flaky_persist(conn, trace, board_id):
        calls["n"] += 1
        if calls["n"] == 2:  # 第二扇窗写跟随格时炸
            raise RuntimeError("注入：扇出途中故障")
        return real_persist(conn, trace, board_id)

    # 再开一扇在途窗，保证拨档要扇出至少两扇
    bid2, wid2, _ = open_latched_window(initial_sec=20)
    monkeypatch.setattr(win_service, "_persist_trace", flaky_persist)

    with pytest.raises(RuntimeError):
        with db() as conn:
            win_service.dial_reset_sec(conn, 55)

    monkeypatch.setattr(win_service, "_persist_trace", real_persist)

    # 同笔收束：板规秒数、拨档流水、跟随格、窗版本全部回到拨档前
    assert client.get("/api/板规/策略").json()["reset_window_sec"] == before_rule
    for w in (wid, wid2):
        detail = client.get(f"/api/复位窗/{w}").json()
        assert [t["version"] for t in detail["跟随格"]] == [0]
        assert detail["窗"]["follow_version"] == 0
    assert not any(d["new_sec"] == 55 for d in client.get("/api/拨窗长流水").json())


# ---------- 已关窗不再吃拨档 ----------

def test_closed_window_ignores_later_dial(client, open_latched_window):
    bid, wid, frozen = open_latched_window(initial_sec=20)
    client.post(f"/api/复位窗/{wid}/关窗", json={})
    r = client.post("/api/板规", json={"key": "reset_window_sec", "value": "60"})
    assert r.status_code == 200
    detail = client.get(f"/api/复位窗/{wid}").json()
    assert [t["version"] for t in detail["跟随格"]] == [0]  # 无新跟随痕
    assert detail["窗"]["settled_sec"] == 20
