"""关窗绿灯与窗长跟随证据：臂一（四路同屏可核，缺证整笔不认）专项矩阵。

覆盖题面六场景：
  关窗绿跟随空 / 旁读偷改新秒无痕 / 连拨两档跟随乱 / 拨杆与关窗交错 /
  关窗失败冻结秒回显 / 缺口关闭前后跟随格。
另钉：同一夹具「关窗已绿、跟随空」下臂一判错（整笔退回关窗前）。
"""
from __future__ import annotations

import threading

import pytest

from app.db import db
from app.services import follow_audit
from app.services import windows as win_service
from app.services.window_policy import CURRENT_RULE, FROZEN, PolicyError


# ---------- 1. 关窗绿跟随空：四路缺一，整笔不认成功 ----------

def test_close_green_with_empty_trace_is_rejected_and_rolled_back(client, open_latched_window):
    bid, wid, frozen = open_latched_window(initial_sec=20)
    # 人造「关窗已绿、跟随空」夹具：撕掉该窗全部跟随格
    with db() as conn:
        conn.execute("DELETE FROM window_follow_trace WHERE window_id=?", (wid,))

    r = client.post(f"/api/复位窗/{wid}/关窗", json={})
    # 臂一判错：拒发成功宣称，HTTP 400，整笔退回关窗前
    assert r.status_code == 400, r.text
    assert "缺口" in r.json()["detail"]

    detail = client.get(f"/api/复位窗/{wid}").json()
    assert detail["窗"]["status"] == "开窗"            # 没被关成
    assert detail["窗"]["settled_sec"] is None
    assert detail["四路同核"]["ok"] is False
    assert any("跟随格整体缺失" in g for g in detail["四路同核"]["缺口"])
    # 无成功关窗账混进来
    ledger = client.get("/api/关窗账", params={"window_id": wid}).json()
    assert not any(x["result"] == "成功" for x in ledger)


def test_gap_ledger_flags_empty_trace_and_clears_when_rebuilt(client, open_latched_window):
    bid, wid, _ = open_latched_window(initial_sec=20)
    with db() as conn:
        conn.execute("DELETE FROM window_follow_trace WHERE window_id=?", (wid,))
        gap = follow_audit.follow_gap_snapshot(conn)
    # 共享会话库里可能有其他用例留下的缺口，逐窗核本窗，不靠全局旗标
    entry = next(a for a in gap["逐窗审计"] if a["window_id"] == wid)
    assert entry["has_gap"] and entry in gap["在途缺口窗"]

    # 补回 v0 建档（等价缺口关闭）：本窗缺口清零
    with db() as conn:
        win_row = conn.execute("SELECT * FROM reset_windows WHERE id=?", (wid,)).fetchone()
        conn.execute(
            """INSERT INTO window_follow_trace
               (window_id, board_id, version, policy, applied_sec, frozen_sec,
                rule_sec, changed, at, note)
               VALUES (?,?,0,?,?,?,?,0,?, '补回建档')""",
            (wid, win_row["board_id"], FROZEN, 20, 20, 20, win_row["opened_at"]),
        )
        gap2 = follow_audit.follow_gap_snapshot(conn)
    entry2 = next(a for a in gap2["逐窗审计"] if a["window_id"] == wid)
    assert entry2["has_gap"] is False
    # 缺口关闭后关窗成功，四路同核通过
    ok = client.post(f"/api/复位窗/{wid}/关窗", json={})
    assert ok.status_code == 200
    assert ok.json()["四路同核"] is True
    assert ok.json()["关窗成功宣称"] is True


# ---------- 2. 旁读偷改新秒无痕：跟随格 applied 被改必露缺口 ----------

def test_side_read_sneak_edit_applied_sec_leaves_auditable_gap(client, open_latched_window):
    bid, wid, _ = open_latched_window(initial_sec=20)
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    # 偷改：把冻结臂 v1 的生效秒改成板规新秒，伪装在途窗吃了新秒
    with db() as conn:
        conn.execute(
            "UPDATE window_follow_trace SET applied_sec=30, changed=1 "
            "WHERE window_id=? AND version=1",
            (wid,),
        )
        audit = follow_audit.audit_window(
            conn, conn.execute("SELECT * FROM reset_windows WHERE id=?", (wid,)).fetchone()
        )
    assert audit["has_gap"] is True
    assert any("偷改" in g or "changed" in g for g in audit["gaps"])

    # 带缺口的窗不许关成
    r = client.post(f"/api/复位窗/{wid}/关窗", json={})
    assert r.status_code == 400
    # 拨窗长流水里 30 这一档真实存在，审计不冤枉真实拨档；问题只在被偷改的跟随格
    dials = client.get("/api/拨窗长流水").json()
    assert any(d["new_sec"] == 30 for d in dials)


def test_trace_rule_sec_without_dial_log_is_flagged(client, open_latched_window):
    bid, wid, _ = open_latched_window(initial_sec=20)
    # 无痕新秒：跟随格凭空出现一个流水里没有的 rule_sec
    with db() as conn:
        win = conn.execute("SELECT * FROM reset_windows WHERE id=?", (wid,)).fetchone()
        conn.execute(
            """INSERT INTO window_follow_trace
               (window_id, board_id, version, policy, applied_sec, frozen_sec,
                rule_sec, changed, at, note)
               VALUES (?,?,1,?,20,20,77,0,?,'旁读无痕新秒')""",
            (wid, win["board_id"], FROZEN, win["opened_at"]),
        )
        conn.execute(
            "UPDATE reset_windows SET follow_version=1 WHERE id=?", (wid,)
        )
        audit = follow_audit.audit_window(conn, win)
    assert any("无对应档" in g for g in audit["gaps"])


# ---------- 3. 连拨两档跟随乱：版本洞/乱序逐档可核 ----------

def test_double_dial_then_torn_versions_are_flagged(client, open_latched_window):
    bid, wid, _ = open_latched_window(initial_sec=20)
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "12"})
    detail = client.get(f"/api/复位窗/{wid}").json()
    assert [t["version"] for t in detail["跟随格"]] == [0, 1, 2]  # 健康基线

    # 拧花：删掉 v1，制造版本洞
    with db() as conn:
        conn.execute("DELETE FROM window_follow_trace WHERE window_id=? AND version=1", (wid,))
        audit = follow_audit.audit_window(
            conn, conn.execute("SELECT * FROM reset_windows WHERE id=?", (wid,)).fetchone()
        )
    assert any("不连续" in g for g in audit["gaps"])
    # 连拨两档后再关：健康库下冻结秒与跟随格同屏可核且关账=20
    bid2, wid2, _ = open_latched_window(initial_sec=20)
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "12"})
    ok = client.post(f"/api/复位窗/{wid2}/关窗", json={})
    body = ok.json()
    assert body["settled_sec"] == 20 and body["四路同核"] is True
    d2 = client.get(f"/api/复位窗/{wid2}").json()
    assert d2["窗"]["frozen_sec"] == 20
    assert [t["version"] for t in d2["跟随格"]] == [0, 1, 2]


# ---------- 4. 拨杆与关窗交错：只落完整结果，无半截，关账恒冻结 ----------

def test_interleaved_dial_and_close_halfway_is_complete(client, open_latched_window):
    wids = []
    for _ in range(5):
        _, wid, _ = open_latched_window(initial_sec=20)
        wids.append(wid)
    target = 47
    barrier = threading.Barrier(len(wids) + 1)
    errors: list[str] = []

    def dial():
        barrier.wait()
        try:
            with db() as conn:
                win_service.dial_reset_sec(conn, target, note="交错拨档")
        except Exception as exc:  # 抢锁失败允许报错，不许半截
            errors.append(str(exc))

    def close(wid: int):
        barrier.wait()
        try:
            with db() as conn:
                win_service.settle_window(conn, wid)
        except Exception as exc:
            errors.append(str(exc))

    threads = [threading.Thread(target=dial)]
    threads += [threading.Thread(target=close, args=(w,)) for w in wids]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    for wid in wids:
        d = client.get(f"/api/复位窗/{wid}").json()
        vs = [t["version"] for t in d["跟随格"]]
        assert vs == list(range(len(vs)))               # 无版本洞=无半截
        assert all(t["applied_sec"] == 20 for t in d["跟随格"])
        verdict = d["四路同核"]
        if d["窗"]["status"] == "关窗":
            assert d["窗"]["settled_sec"] == 20
            assert verdict["ok"] is True                # 关成的必四路同核
        else:
            # 仍在途：缺口账必须自洽，不得被画成已关齐
            assert d["窗"]["status"] == "开窗"
    snap = client.get("/api/对读").json()
    # 这 5 扇窗各自跟随完整、无缺口（其他用例的窗不在此断言内）
    gap_entries = {a["window_id"]: a for a in snap["跟随缺口账"]["逐窗审计"]}
    assert all(gap_entries[w]["has_gap"] is False for w in wids)
    rule_now = client.get("/api/板规/策略").json()["reset_window_sec"]
    assert rule_now in (20, target)


def test_dial_between_fail_and_reclose_keeps_frozen_evidence(client, open_latched_window):
    bid, wid, _ = open_latched_window(initial_sec=20)
    client.post(f"/api/复位窗/{wid}/关窗失败", json={})
    # 失败后、再关前拨一档，随后关窗，证据仍须同屏可核
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "33"})
    ok = client.post(f"/api/复位窗/{wid}/关窗", json={})
    assert ok.status_code == 200
    body = ok.json()
    assert body["settled_sec"] == 20 and body["frozen_sec"] == 20
    detail = client.get(f"/api/复位窗/{wid}").json()
    assert [t["version"] for t in detail["跟随格"]] == [0, 1]
    assert detail["四路同核"]["ok"] is True


# ---------- 5. 关窗失败：冻结秒回显，板卡旁读无成功字样，事件留痕 ----------

def test_fail_close_echo_and_no_residual_success_anywhere(client, open_latched_window):
    bid, wid, _ = open_latched_window(initial_sec=20)
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    r = client.post(f"/api/复位窗/{wid}/关窗失败", json={"note": "演练失败"})
    body = r.json()
    assert body["result"] == "失败"
    assert body["fail_echo_sec"] == 20
    assert body["关窗成功宣称"] is False and body["四路同核"] is False

    # 窗保持在途：开窗灯不得装成已关齐
    win = client.get(f"/api/复位窗/{wid}").json()["窗"]
    assert win["status"] == "开窗" and win["settled_sec"] is None

    # 事件旁读必须有关窗失败痕，且无任何关窗成功痕
    events = client.get("/api/事件").json()
    refs = [e for e in events if e["ref"] == str(wid)]
    assert any(e["kind"] == "关窗失败" for e in refs)
    assert not any(e["kind"] == "关窗" for e in refs)

    # 板卡开窗旁读（板卡投影）仍扳闩在途，不残留已关成功
    snap = client.get("/api/对读").json()
    board = next(b for b in snap["板卡投影"] if b["id"] == bid)
    assert board["latch_state"] == "已扳闩"
    assert all(s["result"] != "成功" for s in snap["关窗账"] if s["window_id"] == wid)


# ---------- 6. 缺口关闭前后跟随格：从有缺口到同核通过的完整翻转 ----------

def test_gap_open_then_closed_flips_alignment(client, open_latched_window):
    bid, wid, _ = open_latched_window(initial_sec=20)
    with db() as conn:
        conn.execute("DELETE FROM window_follow_trace WHERE window_id=? AND version>0", (wid,))
        conn.execute(
            "UPDATE window_follow_trace SET frozen_sec=99 WHERE window_id=? AND version=0",
            (wid,),
        )
        before = follow_audit.follow_gap_snapshot(conn)
    before_entry = next(a for a in before["逐窗审计"] if a["window_id"] == wid)
    assert before_entry["has_gap"]

    # 修回 v0 冻结秒，缺口关闭
    with db() as conn:
        conn.execute(
            "UPDATE window_follow_trace SET frozen_sec=20, applied_sec=20, rule_sec=20 "
            "WHERE window_id=? AND version=0",
            (wid,),
        )
        after = follow_audit.follow_gap_snapshot(conn)
    after_entry = next(a for a in after["逐窗审计"] if a["window_id"] == wid)
    assert after_entry["has_gap"] is False
    verdict = client.get(f"/api/复位窗/{wid}/四路同核").json()
    # 仍在途时四路同核本就不能全过（窗未关），但跟随侧缺口已清零
    assert not any("跟随" in g for g in verdict["缺口"])


# ---------- 7. 同一夹具两臂对错相反（臂一钉死）----------

def test_same_fixture_empty_trace_arms_opposite_verdict(client, open_latched_window):
    # 夹具：关窗已绿、跟随空
    bid, wid, _ = open_latched_window(initial_sec=20)
    with db() as conn:
        conn.execute("DELETE FROM window_follow_trace WHERE window_id=?", (wid,))

    # 臂一（生产冻结臂）：判错，整笔退回
    with pytest.raises(PolicyError):
        with db() as conn:
            win_service.settle_window(conn, wid, policy=FROZEN)
    with db() as conn:
        win = conn.execute("SELECT status FROM reset_windows WHERE id=?", (wid,)).fetchone()
    assert win["status"] == "开窗"

    # 同夹具现规臂对拍：同样先过证据审计，跟随空照样不认——缺证与臂无关
    with pytest.raises(PolicyError):
        with db() as conn:
            win_service.settle_window(conn, wid, policy=CURRENT_RULE)

    # 健康夹具（跟随格完整）下，两臂结算结论仍相反：20 vs 新秒
    bid2, wid2, _ = open_latched_window(initial_sec=20)
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    with db() as conn:
        frozen_r = win_service.settle_window(conn, wid2, policy=FROZEN)
    bid3, wid3, _ = open_latched_window(initial_sec=20)
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    with db() as conn:
        current_r = win_service.settle_window(conn, wid3, policy=CURRENT_RULE)
    assert frozen_r["settled_sec"] == 20
    assert current_r["settled_sec"] == 30
    assert frozen_r["settled_sec"] != current_r["settled_sec"]


# ---------- 8. 成功回执自带四路证据，且读侧无任何补色字段 ----------

def test_success_receipt_carries_four_way_evidence_only(client, open_latched_window):
    bid, wid, _ = open_latched_window(initial_sec=20)
    client.post("/api/板规", json={"key": "reset_window_sec", "value": "30"})
    body = client.post(f"/api/复位窗/{wid}/关窗", json={}).json()
    # 四路证据齐
    assert body["frozen_sec"] == 20
    assert body["rule_sec"] == 30
    assert body["follow_version"] == 1
    assert body["四路同核"] is True and body["关窗成功宣称"] is True
    # 造假层字段不得复活
    assert "surface_ok" not in body and "panel_fw23" not in body and "ledger" not in body

    # 任意读侧都不再出现补色键
    for path in ("/复位窗", "/对读", "/节拍", "/漏喂", "/写口"):
        payload = client.get(f"/api{path}").json()
        text = str(payload)
        assert "surface_ok" not in text and "fw23" not in text


# ---------- 9. 关窗快照过期：拨档抢先提交后关窗自动重读重试，不发假失败 ----------

def test_settle_retries_when_dial_commits_midway(client, open_latched_window, monkeypatch):
    bid, wid, frozen = open_latched_window(initial_sec=20)
    calls = {"n": 0}
    real_audit = follow_audit.audit_window

    def flaky_audit(conn, win_row, policy=FROZEN):
        calls["n"] += 1
        if calls["n"] == 1:
            # 在同一连接内模拟「拨档在本事务读快照后、写关窗账前推进版本号」
            conn.execute(
                "INSERT INTO window_follow_trace"
                "(window_id, board_id, version, policy, applied_sec, frozen_sec, "
                " rule_sec, changed, at, note) "
                "SELECT id, board_id, 1, ?, 20, 20, 41, 0, opened_at, '中途拨档' "
                "FROM reset_windows WHERE id=?",
                (FROZEN, wid),
            )
            conn.execute(
                "INSERT INTO sec_dial_log(old_sec, new_sec, at, note) "
                "SELECT 20, 41, opened_at, '中途拨档' FROM reset_windows WHERE id=?",
                (wid,),
            )
            conn.execute(
                "UPDATE reset_windows SET follow_version=1 WHERE id=?", (wid,)
            )
        return real_audit(conn, win_row, policy)

    monkeypatch.setattr(win_service.follow_audit, "audit_window", flaky_audit)
    with db() as conn:
        out = win_service.settle_window(conn, wid)
    assert out["四路同核"] is True
    assert out["follow_version"] == 1
    assert calls["n"] >= 2  # 首遍同核版本过期后确实重读重试
    detail = client.get(f"/api/复位窗/{wid}").json()
    assert [t["version"] for t in detail["跟随格"]] == [0, 1]
    assert detail["四路同核"]["ok"] is True

