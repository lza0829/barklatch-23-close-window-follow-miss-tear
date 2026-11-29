"""真实 HTTP 端到端冒烟：对运行中的 uvicorn 走完题面六场景。

运行：BARKLATCH 不参与，直接打 BASE 指向的服务。
  python scripts/smoke_http.py
"""
from __future__ import annotations

import threading

import httpx

BASE = "http://127.0.0.1:12399/api"
FROZEN, CURRENT = "冻结秒", "现规秒"
ok = True


def check(name: str, cond: bool, detail=""):
    global ok
    status = "PASS" if cond else "FAIL"
    if not cond:
        ok = False
    print(f"[{status}] {name} {detail}")


def ensure_sec(c: httpx.Client, sec: int):
    cur = c.get("/板规/策略").json()["reset_window_sec"]
    if cur != sec:
        r = c.post("/板规", json={"key": "reset_window_sec", "value": str(sec)})
        assert r.status_code == 200, r.text


def new_board(c: httpx.Client) -> int:
    return c.post("/板卡", json={"name": f"冒烟板-{threading.get_ident()}-{sec_holder()}", "timeout_sec": 8}).json()["id"]


def sec_holder():
    import itertools
    if not hasattr(sec_holder, "n"):
        sec_holder.n = itertools.count(1)
    return next(sec_holder.n)


def open_window(c: httpx.Client, sec: int):
    bid = new_board(c)
    ensure_sec(c, sec)
    win = c.post("/闩/扳闩", json={"board_id": bid, "reason": "冒烟"}).json()["window"]
    return bid, win["id"], win["frozen_sec"]


def main():
    with httpx.Client(base_url=BASE, timeout=30) as c:
        # 0. 策略钉死 + 写保护
        pol = c.get("/板规/策略").json()
        check("策略钉死=冻结秒", pol["active_policy"] == FROZEN, str(pol["active_policy"]))
        r = c.post("/板规", json={"key": "window_policy", "value": CURRENT})
        check("window_policy 写保护 409", r.status_code == 409, str(r.status_code))

        # 1. 开窗中拨窗长：冻结臂不吃新秒但留痕
        bid, wid, frozen = open_window(c, 20)
        check("开窗冻结=20", frozen == 20, str(frozen))
        dial = c.post("/板规", json={"key": "reset_window_sec", "value": "30"}).json()
        hit = next(a for a in dial["affected"] if a["window_id"] == wid)
        check("开窗中拨长：生效秒仍20/不跟随", hit["applied_sec"] == 20 and not hit["changed"], str(hit))
        detail = c.get(f"/复位窗/{wid}").json()
        check("跟随格版本[0,1]", [t["version"] for t in detail["跟随格"]] == [0, 1])
        check("板规已30而窗冻结20（不混站）",
              c.get("/板规/策略").json()["reset_window_sec"] == 30 and detail["窗"]["frozen_sec"] == 20)

        # 2. 先拨再关：关窗账按旧秒
        s = c.post(f"/复位窗/{wid}/关窗", json={}).json()
        check("先拨再关：关窗账=20/现规30", s["settled_sec"] == 20 and s["rule_sec"] == 30, str(s))

        # 3. 拨档与关窗并发（真实 HTTP 叠发）
        wids = []
        for _ in range(6):
            _, w, _ = open_window(c, 20)
            wids.append(w)
        ensure_sec(c, 20)
        barrier = threading.Barrier(len(wids) + 1)
        errs = []

        def fire(fn):
            barrier.wait()
            try:
                fn()
            except Exception as e:  # 抢锁失败允许报错，不许半截写
                errs.append(str(e))

        threads = [threading.Thread(target=fire, args=(
            lambda: c.post("/板规", json={"key": "reset_window_sec", "value": "45"}),))]
        for w in wids:
            threads.append(threading.Thread(target=fire, args=(lambda w=w: c.post(f"/复位窗/{w}/关窗", json={}),)))
        for t in threads: t.start()
        for t in threads: t.join()
        dirty = False
        for w in wids:
            d = c.get(f"/复位窗/{w}").json()
            vs = [t["version"] for t in d["跟随格"]]
            if vs != list(range(len(vs))) or any(t["applied_sec"] != 20 for t in d["跟随格"]):
                dirty = True
            if d["窗"]["status"] == "关窗" and d["窗"]["settled_sec"] != 20:
                dirty = True
        check("并发拨档/关窗无脏跟随、结算恒20", not dirty, f"errs={errs[:2]}")
        rule_now = c.get("/板规/策略").json()["reset_window_sec"]
        check("并发后板规只落 20 或 45 之一", rule_now in (20, 45), str(rule_now))

        # 4. 关窗失败：冻结秒回显，窗保持在途
        bid2, wid2, _ = open_window(c, 20)
        c.post("/板规", json={"key": "reset_window_sec", "value": "30"})
        f = c.post(f"/复位窗/{wid2}/关窗失败", json={}).json()
        check("关窗失败回显冻结20（非现规30）", f["fail_echo_sec"] == 20, str(f))
        check("失败后窗仍在途", c.get(f"/复位窗/{wid2}").json()["窗"]["status"] == "开窗")
        again = c.post(f"/复位窗/{wid2}/关窗", json={}).json()
        check("失败后可再关且仍按20", again["settled_sec"] == 20, str(again))

        # 5. 连拨两档：跟随痕 v0/v1/v2 逐档可核，生效秒恒冻结
        bid3, wid3, _ = open_window(c, 20)
        c.post("/板规", json={"key": "reset_window_sec", "value": "30"})
        c.post("/板规", json={"key": "reset_window_sec", "value": "12"})
        d3 = c.get(f"/复位窗/{wid3}").json()
        check("连拨两档版本[0,1,2]", [t["version"] for t in d3["跟随格"]] == [0, 1, 2])
        check("连拨两档板规秒序列[20,30,12]", [t["rule_sec"] for t in d3["跟随格"]] == [20, 30, 12])
        check("冻结臂生效秒恒20", all(t["applied_sec"] == 20 for t in d3["跟随格"]))
        dials = c.get("/拨窗长流水").json()
        check("拨窗长流水连拨留两档", {d["new_sec"] for d in dials[:2]} == {12, 30})

        # 6. 两臂只读重放，结论相反，不落库
        rf = c.post(f"/复位窗/{wid3}/重放", json={"policy": FROZEN}).json()
        rc = c.post(f"/复位窗/{wid3}/重放", json={"policy": CURRENT}).json()
        check("重放冻结臂=20", rf["would_settle_sec"] == 20)
        check("重放现规臂=12（与冻结臂相反）", rc["would_settle_sec"] == 12)
        check("重放不改窗状态", c.get(f"/复位窗/{wid3}").json()["窗"]["status"] == "开窗")

        # 7. 四路对齐
        snap = c.get("/对读").json()
        four = all(k in snap for k in ("钉死策略", "板规窗长秒", "开窗投影", "跟随格", "关窗账", "拨窗长流水", "事件旁读"))
        check("对读屏四路齐备", four)
        check("事件旁读含拨窗长/关窗",
              any(e["kind"] in ("拨窗长", "关窗", "关窗失败") for e in snap["事件旁读"]))

    print("\nSMOKE", "ALL PASS" if ok else "HAS FAILURE")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
