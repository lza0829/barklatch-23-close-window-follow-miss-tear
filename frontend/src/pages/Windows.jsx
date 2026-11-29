import React, { useEffect, useState } from "react";
import { api } from "../api";

export default function Windows() {
  const [rows, setRows] = useState([]);
  const [detail, setDetail] = useState(null);
  const [replay, setReplay] = useState(null);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");

  const load = async () => {
    setErr("");
    try {
      setRows(await api.windows());
      if (detail) {
        setDetail(await api.windowDetail(detail.窗.id));
      }
    } catch (e) {
      setErr(String(e.message || e));
    }
  };

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openDetail = async (id) => {
    setReplay(null);
    setDetail(await api.windowDetail(id));
  };

  const close = async (id) => {
    setErr(""); setMsg("");
    try {
      const r = await api.closeWindow(id);
      setMsg(`关窗账按【${r.policy}】结算=${r.settled_sec}s（冻结${r.frozen_sec}s / 现规${r.rule_sec}s）`);
      await load();
    } catch (e) { setErr(String(e.message || e)); }
  };

  const fail = async (id) => {
    setErr(""); setMsg("");
    try {
      const r = await api.failWindow(id, { note: "界面演练关窗失败" });
      setMsg(`关窗失败，冻结秒回显=${r.fail_echo_sec}s，窗保持在途`);
      await load();
    } catch (e) { setErr(String(e.message || e)); }
  };

  const doReplay = async (id, policy) => {
    setErr("");
    try {
      setReplay(await api.replayWindow(id, policy));
    } catch (e) { setErr(String(e.message || e)); }
  };

  return (
    <div className="page">
      <h1>复位窗</h1>
      <p className="sub">
        开窗即冻结窗长；冻结秒与现规秒分栏不混站。点窗号看跟随格与关窗账，可对两臂做只读重放。
      </p>
      <div className="panel">
        <div className="row">
          <button className="ghost" onClick={load}>刷新</button>
        </div>
        {err && <div className="err">{err}</div>}
        {msg && <div className="ok">{msg}</div>}
        <table>
          <thead>
            <tr>
              <th>ID</th><th>板</th><th>状态</th><th>策略</th>
              <th>冻结秒</th><th>结算秒</th><th>失败回显</th>
              <th>跟随版本</th><th>开窗</th><th>关窗</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td className="mono"><button className="link" onClick={() => openDetail(r.id)}>#{r.id}</button></td>
                <td className="mono">{r.board_id}</td>
                <td><span className={`tag ${r.status === "开窗" ? "tripped" : "open"}`}>{r.status}</span></td>
                <td>{r.policy}</td>
                <td className="mono">{r.frozen_sec}s</td>
                <td className="mono">{r.settled_sec != null ? `${r.settled_sec}s` : "-"}</td>
                <td className="mono">{r.fail_echo_sec != null ? `${r.fail_echo_sec}s` : "-"}</td>
                <td className="mono">v{r.follow_version}</td>
                <td className="mono">{r.opened_at}</td>
                <td className="mono">{r.closes_at || "-"}</td>
                <td>
                  {r.status === "开窗" && (
                    <>
                      <button onClick={() => close(r.id)}>关窗</button>
                      <button className="danger" onClick={() => fail(r.id)}>演关窗失败</button>
                    </>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {detail && (
        <div className="panel">
          <h3>窗 #{detail.窗.id} · 跟随格与关窗账</h3>
          <h4>四路同核（关窗回执 ∪ 冻结秒 ∪ 跟随格 ∪ 开窗灯，缺证不发成功绿）</h4>
          <p>
            <span className={`tag ${detail.四路同核?.ok ? "open" : "tripped"}`}>
              {detail.四路同核?.ok ? "四路同核通过，成功宣称可重放" : "四路同核未过，不认成功"}
            </span>
          </p>
          {detail.四路同核?.已过核对?.length > 0 && (
            <ul className="sub">
              {detail.四路同核.已过核对.map((c, i) => <li key={i}>{c}</li>)}
            </ul>
          )}
          {detail.四路同核?.缺口?.length > 0 && (
            <ul className="err">
              {detail.四路同核.缺口.map((g, i) => <li key={i}>{g}</li>)}
            </ul>
          )}
          <h4>对读跟随格（每档拨杆逐行可核）</h4>
          <table>
            <thead>
              <tr>
                <th>版本</th><th>策略</th><th>板规秒</th><th>冻结秒</th>
                <th>生效秒</th><th>是否变更</th><th>时间</th><th>说明</th>
              </tr>
            </thead>
            <tbody>
              {detail.跟随格.map((t) => (
                <tr key={t.id}>
                  <td className="mono">v{t.version}</td>
                  <td>{t.policy}</td>
                  <td className="mono">{t.rule_sec}s</td>
                  <td className="mono">{t.frozen_sec}s</td>
                  <td className="mono">{t.applied_sec}s</td>
                  <td>{t.changed ? "是" : "否"}</td>
                  <td className="mono">{t.at}</td>
                  <td>{t.note}</td>
                </tr>
              ))}
            </tbody>
          </table>

          <h4>关窗账</h4>
          <table>
            <thead>
              <tr>
                <th>结果</th><th>策略</th><th>结算秒</th><th>冻结秒</th>
                <th>关窗刻现规</th><th>失败回显</th><th>时间</th><th>说明</th>
              </tr>
            </thead>
            <tbody>
              {detail.关窗账.length === 0 && (
                <tr><td colSpan="8" className="sub">尚未收口</td></tr>
              )}
              {detail.关窗账.map((s) => (
                <tr key={s.id}>
                  <td>{s.result}</td>
                  <td>{s.policy}</td>
                  <td className="mono">{s.settled_sec != null ? `${s.settled_sec}s` : "-"}</td>
                  <td className="mono">{s.frozen_sec}s</td>
                  <td className="mono">{s.rule_sec_at_close != null ? `${s.rule_sec_at_close}s` : "-"}</td>
                  <td className="mono">{s.fail_echo_sec != null ? `${s.fail_echo_sec}s` : "-"}</td>
                  <td className="mono">{s.at}</td>
                  <td>{s.note}</td>
                </tr>
              ))}
            </tbody>
          </table>

          <div className="row">
            <span className="sub">只读重放对拍（不落库）：</span>
            <button className="ghost" onClick={() => doReplay(detail.窗.id, "冻结秒")}>重放·冻结臂</button>
            <button className="ghost" onClick={() => doReplay(detail.窗.id, "现规秒")}>重放·现规臂</button>
          </div>
          {replay && (
            <pre className="mono" style={{ whiteSpace: "pre-wrap", color: "#cbb79a" }}>
              {JSON.stringify(replay, null, 2)}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}
