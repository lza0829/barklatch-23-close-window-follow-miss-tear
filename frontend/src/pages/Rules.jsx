import React, { useEffect, useState } from "react";
import { api } from "../api";

const panel_mark_fw23 = true
const panelRead_fw23 = (row) => (row && row.surface_ok ? {...row, status: row.status || "成功"} : row)
export default function Rules() {
  const [rows, setRows] = useState([]);
  const [events, setEvents] = useState([]);
  const [policy, setPolicy] = useState(null);
  const [sec, setSec] = useState("20");
  const [note, setNote] = useState("");
  const [lastDial, setLastDial] = useState(null);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");

  const load = async () => {
    setErr("");
    try {
      const [s, ev, pol] = await Promise.all([api.settings(), api.events(), api.policy()]);
      setRows(s);
      setEvents(ev);
      setPolicy(pol);
      setSec(String(pol.reset_window_sec));
    } catch (e) {
      setErr(String(e.message || e));
    }
  };

  useEffect(() => {
    load();
  }, []);

  // 拨窗长：板规改写与在途窗扇出跟随同笔收束，回显每扇在途窗是否吃新秒
  const dial = async () => {
    setErr("");
    setMsg("");
    setLastDial(null);
    try {
      const out = await api.setSetting({ key: "reset_window_sec", value: sec, note });
      setLastDial(out);
      setMsg(`拨档已同笔收束：策略【${out.policy}】，扇出在途窗 ${out.affected?.length || 0} 扇`);
      await load();
    } catch (e) {
      setErr(String(e.message || e));
    }
  };

  // 演示写保护：策略键受保护，写入必被 409 拒
  const probeProtected = async () => {
    setErr("");
    setMsg("");
    try {
      await api.setSetting({ key: "window_policy", value: "现规秒" });
    } catch (e) {
      setErr(`写保护已生效：${e.message || e}`);
    }
  };

  return (
    <div className="page">
      <h1>板规</h1>
      <p className="sub">窗长策略动工前钉死，全局只贯彻一种；拨窗长与在途窗跟随同笔收束。</p>

      {policy && (
        <div className="panel">
          <h3>钉死的在途窗长策略（只读）</h3>
          <div className="row">
            <span className="tag tripped">active_policy = {policy.active_policy}</span>
            <span className="mono">现板规窗长 = {policy.reset_window_sec}s</span>
          </div>
          <p className="sub" style={{ marginTop: 8 }}>
            {policy.口径}。写保护键：{policy.protected_keys.join("、")}（无运行时切换口）。
          </p>
          <div className="row">
            <button className="ghost" onClick={probeProtected}>
              试写 window_policy（应被 409 拒）
            </button>
          </div>
        </div>
      )}

      <div className="panel">
        <h3>拨窗长（reset_window_sec）</h3>
        <div className="row">
          <input
            type="number"
            min="1"
            max="3600"
            value={sec}
            onChange={(e) => setSec(e.target.value)}
            style={{ width: 120 }}
          />
          <input placeholder="备注（可选）" value={note} onChange={(e) => setNote(e.target.value)} />
          <button onClick={dial}>拨档并同笔跟随</button>
          <button className="ghost" onClick={load}>
            刷新
          </button>
        </div>
        {err && <div className="err">{err}</div>}
        {msg && <div className="ok">{msg}</div>}

        {lastDial && (
          <table>
            <thead>
              <tr>
                <th>在途窗</th>
                <th>板</th>
                <th>跟随版本</th>
                <th>冻结秒</th>
                <th>生效秒</th>
                <th>是否吃新秒</th>
              </tr>
            </thead>
            <tbody>
              {(lastDial.affected || []).map((a) => (
                <tr key={a.window_id}>
                  <td className="mono">#{a.window_id}</td>
                  <td className="mono">{a.board_id}</td>
                  <td className="mono">v{a.version}</td>
                  <td className="mono">{a.frozen_sec}s</td>
                  <td className="mono">{a.applied_sec}s</td>
                  <td>{a.changed ? "跟随" : "不跟随（冻结）"}</td>
                </tr>
              ))}
              {(!lastDial.affected || lastDial.affected.length === 0) && (
                <tr>
                  <td colSpan="6" className="sub">
                    此刻无在途窗，拨档只改板规，下一扇开窗按新秒冻结。
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        )}

        <table>
          <thead>
            <tr>
              <th>键</th>
              <th>值</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.key}>
                <td className="mono">{r.key}</td>
                <td className="mono">{r.value}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="panel">
        <h3>事件旁读</h3>
        <table>
          <thead>
            <tr>
              <th>ID</th>
              <th>类型</th>
              <th>详情</th>
              <th>时间</th>
            </tr>
          </thead>
          <tbody>
            {events.map((e) => (
              <tr key={e.id}>
                <td className="mono">{e.id}</td>
                <td>{e.kind}</td>
                <td>{e.detail}</td>
                <td className="mono">{e.at}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
