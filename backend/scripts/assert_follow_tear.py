"""跟随撕裂断言脚本：把「关窗成功宣称须四路可重放」做成可独立重放的检查器。

两种用法：
  1. 对运行中的服务（默认 http://127.0.0.1:12399/api，可用 BASE 覆盖）：
       python scripts/assert_follow_tear.py
  2. 对一个 SQLite 库文件直连（不经 HTTP）：
       python scripts/assert_follow_tear.py --db /path/to/barklatch.db

断言内容（任一不过即退出码 1）：
  A. 不存在「窗已关窗成功、跟随格却为空或缺档」的撕裂行；
  B. 每扇窗跟随格版本从 v0 连续、冻结秒随行不被篡改；
  C. 冻结臂下 applied 恒等于冻结秒、changed 恒 false；
  D. 跟随格 rule_sec 在拨窗长流水中有据（旁读偷改新秒必露）；
  E. 成功关窗账必有对应事件旁读「关窗」行，且结算秒=冻结秒；
  F. 关窗失败账的窗仍在途、冻结秒回显在账、旁读有「关窗失败」痕。
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.services import follow_audit  # noqa: E402
from app.services.window_policy import FROZEN  # noqa: E402


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def assert_db(conn: sqlite3.Connection) -> list[str]:
    failures: list[str] = []
    gap = follow_audit.follow_gap_snapshot(conn, FROZEN)

    # A/B/C/D：逐窗跟随格审计
    for a in gap["逐窗审计"]:
        if a["has_gap"]:
            failures.append(f"窗#{a['window_id']} 跟随撕裂：{'；'.join(a['gaps'])}")

    # E：成功关窗账必须四路可重放
    for win in conn.execute("SELECT * FROM reset_windows ORDER BY id").fetchall():
        wid = win["id"]
        ledger = conn.execute(
            "SELECT * FROM window_settlements WHERE window_id=? ORDER BY id", (wid,)
        ).fetchall()
        success = [s for s in ledger if s["result"] == "成功"]
        if win["status"] == "关窗":
            if not success:
                failures.append(f"窗#{wid} 状态已关窗却无成功关窗账（假绿）")
                continue
            verdict = follow_audit.four_way_close_verdict(conn, wid, FROZEN)
            if not verdict["ok"]:
                failures.append(
                    f"窗#{wid} 四路同核不过：{'；'.join(verdict['缺口'])}"
                )
        # F：失败账的窗必须仍在途且冻结秒回显
        for s in ledger:
            if s["result"] == "失败":
                if win["status"] != "开窗":
                    failures.append(f"窗#{wid} 有关窗失败账但窗已不在途")
                if s["fail_echo_sec"] != win["frozen_sec"]:
                    failures.append(
                        f"窗#{wid} 失败回显 {s['fail_echo_sec']}≠冻结 {win['frozen_sec']}"
                    )
        fail_events = conn.execute(
            "SELECT 1 FROM events WHERE ref=? AND kind='关窗失败' LIMIT 1", (str(wid),)
        ).fetchall()
        if any(s["result"] == "失败" for s in ledger) and not fail_events:
            failures.append(f"窗#{wid} 关窗失败在事件旁读无痕")

    return failures


def assert_http(base: str) -> list[str]:
    import httpx

    failures: list[str] = []
    with httpx.Client(base_url=base, timeout=30) as c:
        snap = c.get("/对读")
        if snap.status_code != 200:
            return [f"对读屏不可用：HTTP {snap.status_code} {snap.text[:120]}"]
        data = snap.json()
        for a in data["跟随缺口账"]["逐窗审计"]:
            if a["has_gap"]:
                failures.append(f"窗#{a['window_id']} 跟随撕裂：{'；'.join(a['gaps'])}")
        for w in data["开窗投影"]:
            # 在途窗不得带成功宣称色
            if w.get("settle_result") == "成功":
                failures.append(f"在途窗#{w['id']} 残留成功宣称")
        for s in data["关窗账"]:
            v = c.get(f"/复位窗/{s['window_id']}/四路同核").json()
            if s["result"] == "成功" and not v["ok"]:
                failures.append(
                    f"窗#{s['window_id']} 成功账但四路同核不过：{'；'.join(v['缺口'])}"
                )
        # 读侧不得复活任何补色键
        if "surface_ok" in snap.text or "fw23" in snap.text:
            failures.append("对读屏残留造假层字段 surface_ok/fw23")
    return failures


def main() -> int:
    if "--db" in sys.argv:
        db_path = sys.argv[sys.argv.index("--db") + 1]
        conn = _connect(db_path)
        try:
            failures = assert_db(conn)
        finally:
            conn.close()
    else:
        base = os.environ.get("BASE", "http://127.0.0.1:12399/api")
        failures = assert_http(base)

    if failures:
        print("跟随撕裂断言失败：")
        for f in failures:
            print(f"  [FAIL] {f}")
        print(f"\n共 {len(failures)} 处撕裂")
        return 1
    print("[PASS] 跟随撕裂断言全部通过：关窗成功宣称均可由四路证据重放，无假绿、无无痕偷改")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
