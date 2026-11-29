"""拨杆与关窗交错半截脚本：并发/交错下发拨窗长与关窗，断言只可能落成完整结果。

两种用法：
  1. 对运行中的服务（默认 http://127.0.0.1:12399/api，可用 BASE 覆盖）：
       python scripts/dial_close_interleave.py
  2. 对一个 SQLite 库文件直连（不经 HTTP，用服务层真实事务）：
       python scripts/dial_close_interleave.py --db /path/to/barklatch.db

半截不变量（任一不过即退出码 1）：
  - 每扇窗跟随格版本从 v0 连续无洞，无半行跟随格；
  - 冻结臂下每档 applied/frozen 恒等于开窗冻结秒；
  - 已关窗 settled_sec 只能是冻结秒，且成功账必过四路同核；
  - 全局板规秒与拨窗长流水一致：每档要么整体成一笔，要么没成，绝不重复/半截；
  - 连拨两档后再关的窗，冻结秒与跟随格须同屏可核（v0..v2 完整）。
"""
from __future__ import annotations

import os
import sqlite3
import sys
import threading
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.services import follow_audit, windows as win_service  # noqa: E402
from app.services.window_policy import FROZEN  # noqa: E402


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _check_windows(conn: sqlite3.Connection, wids: list[int], frozen: int) -> list[str]:
    failures: list[str] = []
    for wid in wids:
        win = conn.execute("SELECT * FROM reset_windows WHERE id=?", (wid,)).fetchone()
        traces = conn.execute(
            "SELECT * FROM window_follow_trace WHERE window_id=? ORDER BY version", (wid,)
        ).fetchall()
        versions = [t["version"] for t in traces]
        if versions != list(range(len(versions))):
            failures.append(f"窗#{wid} 跟随版本有洞：{versions}（半截脏跟随）")
        for t in traces:
            if t["applied_sec"] != frozen or t["frozen_sec"] != frozen:
                failures.append(
                    f"窗#{wid} v{t['version']} 秒数被改：applied={t['applied_sec']} frozen={t['frozen_sec']}"
                )
        if win["status"] == "关窗":
            if win["settled_sec"] != frozen:
                failures.append(f"窗#{wid} 关账 {win['settled_sec']}≠冻结 {frozen}")
            verdict = follow_audit.four_way_close_verdict(conn, wid, FROZEN)
            if not verdict["ok"]:
                failures.append(f"窗#{wid} 已关但四路同核不过：{'；'.join(verdict['缺口'])}")
    return failures


def run_db(db_path: str) -> list[str]:
    """服务层真实并发：多扇在途窗 + 全局拨档 + 关窗同刻叠发。"""
    conn = _connect(db_path)
    failures: list[str] = []
    try:
        # 布 5 扇冻结 20s 的在途窗（直接走领域服务，保持脚本可独立运行）
        from app.services.common import now_iso

        board = conn.execute("SELECT id FROM boards ORDER BY id LIMIT 1").fetchone()
        if board is None:
            cur = conn.execute(
                "INSERT INTO boards(name, timeout_sec, latch_state, feed_generation, last_feed_at) "
                "VALUES ('交错脚本板', 8, '开闩', 1, ?)",
                (now_iso(),),
            )
            board_id = cur.lastrowid
            conn.commit()
        else:
            board_id = board["id"]

        wids: list[int] = []
        frozen = 20
        conn.execute(
            "INSERT INTO settings(key, value) VALUES ('reset_window_sec', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(frozen),),
        )
        for _ in range(5):
            win = win_service.create_reset_window(conn, board_id, now_iso())
            wids.append(win["window_id"])
        conn.commit()

        target = 47
        barrier = threading.Barrier(len(wids) + 1)
        errors: list[str] = []

        def dial():
            barrier.wait()
            try:
                c = _connect(db_path)
                try:
                    win_service.dial_reset_sec(c, target, note="交错脚本拨档")
                    c.commit()
                finally:
                    c.close()
            except Exception as exc:  # 抢锁失败允许，半截不允许
                errors.append(f"dial: {exc}")

        def close(wid: int):
            barrier.wait()
            try:
                c = _connect(db_path)
                try:
                    win_service.settle_window(c, wid)
                    c.commit()
                finally:
                    c.close()
            except Exception as exc:
                errors.append(f"close#{wid}: {exc}")

        threads = [threading.Thread(target=dial)]
        threads += [threading.Thread(target=close, args=(w,)) for w in wids]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)

        failures += _check_windows(conn, wids, frozen)
        if errors:
            print(f"  [info] {len(errors)} 个抢锁报错（允许，已提交的均须完整）：{errors[:2]}")
        rule = conn.execute(
            "SELECT value FROM settings WHERE key='reset_window_sec'"
        ).fetchone()["value"]
        if int(rule) not in (20, target):
            failures.append(f"板规秒落在非法值 {rule}")
        hits = conn.execute(
            "SELECT COUNT(*) c FROM sec_dial_log WHERE new_sec=?", (target,)
        ).fetchone()["c"]
        if hits > 1:
            failures.append(f"目标拨档出现 {hits} 笔（重复/半截）")

        # 连拨两档后再开一关：v0..v2 与该窗自己的冻结秒同屏可核
        # （并发后板规可能已变成 target，新窗按此刻板规冻结，不能硬编码 20）
        win = win_service.create_reset_window(conn, board_id, now_iso())
        wid2 = win["window_id"]
        frozen2 = win["frozen_sec"]
        conn.commit()
        win_service.dial_reset_sec(conn, frozen2 + 10, note="连拨一档")
        conn.commit()
        win_service.dial_reset_sec(conn, frozen2 + 4, note="连拨二档")
        conn.commit()
        win_service.settle_window(conn, wid2)
        conn.commit()
        traces = conn.execute(
            "SELECT version FROM window_follow_trace WHERE window_id=? ORDER BY version", (wid2,)
        ).fetchall()
        if [t["version"] for t in traces] != [0, 1, 2]:
            failures.append("连拨两档窗跟随版本不齐")
        failures += _check_windows(conn, [wid2], frozen2)
    finally:
        conn.close()
    return failures


def run_http(base: str) -> list[str]:
    import httpx

    failures: list[str] = []
    with httpx.Client(base_url=base, timeout=30) as c:
        # 确保板规 20 后开 5 扇窗；一扇在途窗对应一块独立板（同板不可重复扳闩）
        pol = c.get("/板规/策略").json()
        if pol["reset_window_sec"] != 20:
            c.post("/板规", json={"key": "reset_window_sec", "value": "20"})
        wids = []
        for i in range(5):
            bid = c.post(
                "/板卡", json={"name": f"交错板-{threading.get_ident()}-{i}", "timeout_sec": 8}
            ).json()["id"]
            win = c.post("/闩/扳闩", json={"board_id": bid, "reason": "交错"}).json()["window"]
            wids.append(win["id"])
        target = 47
        barrier = threading.Barrier(len(wids) + 1)
        errs: list[str] = []

        def fire(fn):
            barrier.wait()
            try:
                fn()
            except Exception as exc:
                errs.append(str(exc))

        threads = [threading.Thread(target=fire, args=(
            lambda: c.post("/板规", json={"key": "reset_window_sec", "value": str(target)}),))]
        for w in wids:
            threads.append(threading.Thread(target=fire, args=(lambda w=w: c.post(f"/复位窗/{w}/关窗", json={}),)))
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        for w in wids:
            d = c.get(f"/复位窗/{w}").json()
            vs = [t["version"] for t in d["跟随格"]]
            if vs != list(range(len(vs))):
                failures.append(f"窗#{w} 版本洞 {vs}")
            if any(t["applied_sec"] != 20 for t in d["跟随格"]):
                failures.append(f"窗#{w} 跟随秒被改")
            if d["窗"]["status"] == "关窗":
                if d["窗"]["settled_sec"] != 20 or not d["四路同核"]["ok"]:
                    failures.append(f"窗#{w} 关账或同核异常")
        rule = c.get("/板规/策略").json()["reset_window_sec"]
        if rule not in (20, target):
            failures.append(f"板规非法值 {rule}")
    return failures


def main() -> int:
    if "--db" in sys.argv:
        db_path = sys.argv[sys.argv.index("--db") + 1]
        failures = run_db(db_path)
    else:
        base = os.environ.get("BASE", "http://127.0.0.1:12399/api")
        failures = run_http(base)

    if failures:
        print("拨关交错半截断言失败：")
        for f in failures:
            print(f"  [FAIL] {f}")
        return 1
    print("[PASS] 拨关交错无半截：跟随版本连续、关账恒冻结秒、成功账四路同核、拨档完整成笔")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
