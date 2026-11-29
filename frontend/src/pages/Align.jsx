import React, { useEffect, useState } from "react";
import { api } from "../api";

const panel_mark_fw23 = true
const panelRead_fw23 = (row) => (row && row.surface_ok ? {...row, status: row.status || "成功"} : row)
export default function Align() {
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");

  const load = async () => {
    setErr("");
    try {
      setData(await api.align());
    } catch (e) {
      setErr(String(e.message || e));
    }
  };

  useEffect(() => {
    load();
  }, []);

  return (
    <div className="page">
      <h1>对读屏</h1>
      <p className="sub">
        板规、复位窗、对读屏、事件旁读四路对齐；并发拨档与半截脏跟随回滚后的最终态在此互证。
      </p>
      <div className="panel">
        <div className="row">
          <button className="ghost" onClick={load}>刷新对读</button>
          {data && (
            <>
              <span className="tag tripped">钉死策略：{data.钉死策略}</span>
              <span className="mono">板规窗长：{data.板规窗长秒}s</span>
            </>
          )}
        </div>
        {err && <div className="err">{err}</div>}
      </div>

      {data && (
        <>
          <div className="panel">
            <h3>拨窗长流水（全局有序，连拨两档逐档可核）· {data.拨窗长流水?.length || 0}</h3>
            <table>
              <thead>
                <tr><th>ID</th><th>旧秒</th><th>新秒</th><th>时间</th><th>备注</th></tr>
              </thead>
              <tbody>
                {(data.拨窗长流水 || []).map((d) => (
                  <tr key={d.id}>
                    <td className="mono">{d.id}</td>
                    <td className="mono">{d.old_sec}s</td>
                    <td className="mono">{d.new_sec}s</td>
                    <td className="mono">{d.at}</td>
                    <td>{d.note}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="panel">
            <h3>开窗投影 · {data.开窗投影?.length || 0}（冻结秒与现规秒分栏）</h3>
            <table>
              <thead>
                <tr>
                  <th>窗</th><th>板</th><th>状态</th><th>策略</th>
                  <th>冻结秒</th><th>结算秒</th><th>失败回显</th><th>跟随版本</th>
                </tr>
              </thead>
              <tbody>
                {(data.开窗投影 || []).map((w) => (
                  <tr key={w.id}>
                    <td className="mono">#{w.id}</td>
                    <td className="mono">{w.board_id}</td>
                    <td>{w.status}</td>
                    <td>{w.policy}</td>
                    <td className="mono">{w.frozen_sec}s</td>
                    <td className="mono">{w.settled_sec != null ? `${w.settled_sec}s` : "-"}</td>
                    <td className="mono">{w.fail_echo_sec != null ? `${w.fail_echo_sec}s` : "-"}</td>
                    <td className="mono">v{w.follow_version}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="panel">
            <h3>对读跟随格 · 近 30 行</h3>
            <table>
              <thead>
                <tr>
                  <th>窗</th><th>版本</th><th>策略</th><th>板规秒</th>
                  <th>冻结秒</th><th>生效秒</th><th>变更</th><th>时间</th>
                </tr>
              </thead>
              <tbody>
                {(data.跟随格 || []).map((t) => (
                  <tr key={t.id}>
                    <td className="mono">#{t.window_id}</td>
                    <td className="mono">v{t.version}</td>
                    <td>{t.policy}</td>
                    <td className="mono">{t.rule_sec}s</td>
                    <td className="mono">{t.frozen_sec}s</td>
                    <td className="mono">{t.applied_sec}s</td>
                    <td>{t.changed ? "是" : "否"}</td>
                    <td className="mono">{t.at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="panel">
            <h3>关窗账 · 近 30 笔（失败回显与结算秒同账）</h3>
            <table>
              <thead>
                <tr>
                  <th>窗</th><th>结果</th><th>策略</th><th>结算秒</th>
                  <th>冻结秒</th><th>关窗刻现规</th><th>失败回显</th><th>时间</th>
                </tr>
              </thead>
              <tbody>
                {(data.关窗账 || []).map((s) => (
                  <tr key={s.id}>
                    <td className="mono">#{s.window_id}</td>
                    <td>{s.result}</td>
                    <td>{s.policy}</td>
                    <td className="mono">{s.settled_sec != null ? `${s.settled_sec}s` : "-"}</td>
                    <td className="mono">{s.frozen_sec}s</td>
                    <td className="mono">{s.rule_sec_at_close != null ? `${s.rule_sec_at_close}s` : "-"}</td>
                    <td className="mono">{s.fail_echo_sec != null ? `${s.fail_echo_sec}s` : "-"}</td>
                    <td className="mono">{s.at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="panel">
            <h3>板卡投影</h3>
            <table>
              <thead>
                <tr><th>ID</th><th>名称</th><th>闩态</th><th>世代</th><th>最后喂狗</th></tr>
              </thead>
              <tbody>
                {data.板卡投影?.map((b) => (
                  <tr key={b.id}>
                    <td className="mono">{b.id}</td>
                    <td>{b.name}</td>
                    <td><span className={`tag ${b.latch_state === "开闩" ? "open" : "tripped"}`}>{b.latch_state}</span></td>
                    <td className="mono">{b.feed_generation}</td>
                    <td className="mono">{b.last_feed_at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="panel">
            <h3>待补漏喂 · {data.待补漏喂?.length || 0}</h3>
            <table>
              <thead><tr><th>ID</th><th>板</th><th>详情</th></tr></thead>
              <tbody>
                {(data.待补漏喂 || []).map((m) => (
                  <tr key={m.id}>
                    <td className="mono">{m.id}</td>
                    <td className="mono">{m.board_id}</td>
                    <td>{m.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="panel">
            <h3>事件旁读 · 近 20 条（拨档 / 关窗 / 失败回显都在此）</h3>
            <table>
              <thead>
                <tr><th>ID</th><th>类型</th><th>详情</th><th>时间</th></tr>
              </thead>
              <tbody>
                {(data.事件旁读 || []).map((e) => (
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
        </>
      )}
    </div>
  );
}
