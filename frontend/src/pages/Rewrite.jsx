import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api";

/**
 * 回填后补写落空行 · 同屏联调台
 * 擦除、备块、在途、映射、读写、迁迹同屏；选块一次只听一种。
 */
export default function Rewrite() {
  const [face, setFace] = useState([]);
  const [maps, setMaps] = useState([]);
  const [inflight, setInflight] = useState([]);
  const [erase, setErase] = useState([]);
  const [trail, setTrail] = useState([]);
  const [snap, setSnap] = useState({ free_count: 0, backfilled_free: [], inflight: [] });
  const [ledger, setLedger] = useState([]);
  const [audit, setAudit] = useState([]);
  const [redline, setRedline] = useState({ checks: [], all_green: null });
  const [rules, setRules] = useState({ rewrite_policy: "听原落空" });
  const [lba, setLba] = useState(11);
  const [payload, setPayload] = useState("补11");
  const [target, setTarget] = useState("");
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");

  const load = useCallback(async () => {
    try {
      const [f, m, inf, er, tr, sn, lg, au, rd, rl] = await Promise.all([
        api("/盘面"), api("/映射"), api("/在途"), api("/擦除"), api("/迁迹"),
        api("/回填/快照"), api("/回填/台账"), api("/补写/核验"), api("/补写/对拍"), api("/块规"),
      ]);
      setFace(f); setMaps(m); setInflight(inf); setErase(er); setTrail(tr);
      setSnap(sn); setLedger(lg); setAudit(au); setRedline(rd); setRules(rl);
    } catch (e) {
      setErr(e.message);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const act = async (fn) => {
    setErr(""); setMsg("");
    try { const r = await fn(); if (r && r.detail) setMsg(r.detail); await load(); }
    catch (e) { setErr(e.message); await load(); }
  };

  const blockAt = (phys) => face.find((b) => b.phys_no === phys);
  const setPolicy = (p) => act(() => api("/块规", { method: "POST", body: JSON.stringify({ rewrite_policy: p }) }));
  const cut = () => act(() => api("/读写/半截", { method: "POST", body: JSON.stringify({ lba: Number(lba), payload: "半11" }) }));
  const directWrite = () => act(() => api("/读写/写入", { method: "POST", body: JSON.stringify({ lba: 2, payload: "直写2" }) }));
  const doBackfill = (jobId) => act(() => api("/回填/擦除", { method: "POST", body: JSON.stringify({ ledger_id: jobId }) }));
  const doRollback = (id) => act(() => api("/回填/回退", { method: "POST", body: JSON.stringify({ ledger_id: id }) }));
  const doRewrite = () => act(async () => {
    const body = { lba: Number(lba), payload };
    if (target !== "") body.target_phys = Number(target);
    const r = await api("/补写", { method: "POST", body: JSON.stringify(body) });
    setMsg(`终号 物${r.final_phys}｜旧空 物${r.old_failed_phys}｜${r.policy}｜在途集合=${r.inflight_size_after}｜${r.verdict}`);
    return r;
  });
  const reset = () => act(() => api("/复位", { method: "POST" }));

  const residuals = face.filter((b) => b.kind === "残留");
  const pendingJobs = erase.filter((j) => j.state === "待擦");
  const latest = audit[0];
  const lastLedger = ledger[0];

  return (
    <section className="sheet rewrite">
      <h2>回填后补写落空行 · 同屏联调</h2>

      <div className="form-line">
        <label>选块听谁：
          <select value={rules.rewrite_policy} onChange={(e) => setPolicy(e.target.value)}>
            <option value="听原落空">听原落空（死守旧空11）</option>
            <option value="听新回填">听新回填（改投回填备块）</option>
          </select>
        </label>
        <input type="number" value={lba} onChange={(e) => setLba(e.target.value)} style={{ width: 70 }} />
        <input value={payload} onChange={(e) => setPayload(e.target.value)} style={{ width: 90 }} />
        <input placeholder="落点物理号(空=旧空)" value={target} onChange={(e) => setTarget(e.target.value)} style={{ width: 150 }} />
        <button onClick={cut}>① 半截造落空</button>
        <button onClick={doRewrite}>④ 补写收口</button>
        <button className="ghost" onClick={directWrite}>逻辑号2直写</button>
        <button className="ghost" onClick={reset}>复位夹具</button>
      </div>
      {err && <p className="err">对拍先红：{err}</p>}
      {msg && <p className="okline">{msg}</p>}

      {/* 回填联调三格 + 对拍四格并排 */}
      <div className="kv-grid">
        <div className="kv"><span>回填前空闲拓印</span><b>{lastLedger ? lastLedger.free_before : "—"}</b></div>
        <div className="kv"><span>回填后空闲拓印</span><b>{lastLedger ? lastLedger.free_after : "—"}</b></div>
        <div className="kv"><span>空闲差（须为1才开补写）</span>
          <b className={lastLedger && lastLedger.free_after - lastLedger.free_before === 1 ? "green" : "muted"}>
            {lastLedger ? lastLedger.free_after - lastLedger.free_before : "—"}
          </b>
        </div>
        <div className="kv"><span>当前空闲数</span><b>{snap.free_count}</b></div>
      </div>

      <div className="kv-grid four">
        <div className="kv"><span>旧空11</span><b>{latest ? `物${latest.old_failed_phys}` : "—"}</b></div>
        <div className="kv"><span>回填前空闲</span><b>{latest ? latest.free_before_backfill : "—"}</b></div>
        <div className="kv"><span>回填后空闲</span><b>{latest ? latest.free_after_backfill : "—"}</b></div>
        <div className="kv"><span>终号</span><b className="brass">{latest ? `物${latest.final_phys}` : "—"}</b></div>
      </div>

      <div className="check-row">
        <span className={`lamp ${redline.all_green === true ? "lamp-green" : redline.all_green === false ? "lamp-red" : "lamp-gray"}`}>
          对拍{redline.all_green === true ? "全绿" : redline.all_green === false ? "有红" : "先红（缺擦除或补写）"}
        </span>
        <span className="tag">在途挂号集合大小 = {redline.inflight_size_now ?? inflight.length}</span>
        {redline.checks.map((c) => (
          <span key={c.name} className={`tag ${c.ok ? "green" : "red"}`}>{c.ok ? "✓" : "✗"} {c.name}</span>
        ))}
      </div>

      <div className="panels">
        {/* 擦除 + 回填 */}
        <div className="panel">
          <h3>擦除 / 回填（②）</h3>
          <table>
            <thead><tr><th>擦除号</th><th>物号</th><th>状态</th><th>动作</th></tr></thead>
            <tbody>
              {pendingJobs.map((j) => {
                const b = blockAt(j.phys_no);
                return (
                  <tr key={j.id}>
                    <td>{j.id}</td><td>{j.phys_no}</td>
                    <td>{j.state}{b ? `·${b.kind}` : ""}</td>
                    <td>
                      <button disabled={b && b.kind !== "残留"}
                        title={b && b.kind !== "残留" ? "非残留禁止冒充回填" : ""}
                        onClick={() => doBackfill(j.id)}>擦除回填+1</button>
                    </td>
                  </tr>
                );
              })}
              {pendingJobs.length === 0 && <tr><td colSpan="4">无待擦行</td></tr>}
            </tbody>
          </table>
          <h4>回填台账（半11同回）</h4>
          <table>
            <thead><tr><th>号</th><th>回填物号</th><th>前空闲</th><th>后空闲</th><th>差</th><th>状态</th><th></th></tr></thead>
            <tbody>
              {ledger.map((l) => (
                <tr key={l.id}>
                  <td>{l.id}</td><td>{l.inflate_no}</td><td>{l.free_before}</td><td>{l.free_after}</td>
                  <td className={l.free_after - l.free_before === 1 ? "green" : ""}>{l.free_after - l.free_before}</td>
                  <td>{l.state}</td>
                  <td>{l.state === "已回填" && <button className="ghost" onClick={() => doRollback(l.id)}>回退</button>}</td>
                </tr>
              ))}
              {ledger.length === 0 && <tr><td colSpan="7">空回11甲另袋：暂无回填</td></tr>}
            </tbody>
          </table>
        </div>

        {/* 备块池 */}
        <div className="panel">
          <h3>备块池（空闲 {snap.free_count}）</h3>
          <table>
            <thead><tr><th>物号</th><th>状态</th><th>空闲可核</th><th>回填来源</th></tr></thead>
            <tbody>
              {face.filter((b) => ["备用", "落空", "残留"].includes(b.kind)).map((b) => (
                <tr key={b.phys_no}>
                  <td>{b.phys_no}</td><td>{b.kind}</td>
                  <td>{b.kind === "备用" && !maps.some((m) => m.phys_no === b.phys_no) ? "是" : "—"}</td>
                  <td>{snap.backfilled_free.includes(b.phys_no) ? "回填" : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* 在途 */}
        <div className="panel">
          <h3>在途（错位挂账，集合大小须收口到0/1）</h3>
          <table>
            <thead><tr><th>逻辑号</th><th>挂物理号</th><th>旧空11</th><th>对齐</th></tr></thead>
            <tbody>
              {inflight.map((r) => (
                <tr key={r.lba}><td>{r.lba}</td><td>物{r.phys_no}</td><td>物{r.old_failed_phys}</td><td>{r.align}</td></tr>
              ))}
              {inflight.length === 0 && <tr><td colSpan="4">无在途</td></tr>}
            </tbody>
          </table>
          <h4>补写核验（终号 / 在途集合 / 迁迹）</h4>
          <table>
            <thead><tr><th>逻</th><th>旧空</th><th>终号</th><th>策略</th><th>碰块</th><th>在途</th><th>迁迹</th><th>判定</th></tr></thead>
            <tbody>
              {audit.map((a) => (
                <tr key={a.id}>
                  <td>{a.lba}</td><td>物{a.old_failed_phys}</td><td>物{a.final_phys}</td>
                  <td>{a.policy}</td><td>{a.touched_count}</td><td>{a.inflight_size_after}</td>
                  <td className={a.trail_phys === a.final_phys ? "green" : "red"}>物{a.trail_phys}</td>
                  <td className={a.verdict === "通过" ? "green" : "red"}>{a.verdict}</td>
                </tr>
              ))}
              {audit.length === 0 && <tr><td colSpan="8">尚无补写账</td></tr>}
            </tbody>
          </table>
        </div>

        {/* 映射 */}
        <div className="panel">
          <h3>映射（终号须与迁迹一致）</h3>
          <table>
            <thead><tr><th>逻辑号</th><th>物理号</th><th>代次</th><th>对齐</th></tr></thead>
            <tbody>
              {maps.map((m) => (
                <tr key={m.lba} className={m.align === "错位" ? "row-dirty" : ""}>
                  <td>{m.lba}</td><td>物{m.phys_no}</td><td>{m.generation}</td><td>{m.align}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* 读写/盘面 */}
        <div className="panel">
          <h3>盘面 / 读写落点</h3>
          <table>
            <thead><tr><th>物号</th><th>状态</th><th>逻号</th><th>字节</th><th>磨损</th></tr></thead>
            <tbody>
              {face.map((b) => (
                <tr key={b.phys_no} className={`kind-${b.kind}`}>
                  <td>{b.phys_no}</td><td>{b.kind}</td><td>{b.lba ?? "—"}</td>
                  <td>{b.payload || "空"}</td><td>{b.wear}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* 迁迹 */}
        <div className="panel">
          <h3>迁迹（补写物理号跟终号）</h3>
          <table>
            <thead><tr><th>类</th><th>逻</th><th>从</th><th>到</th><th>说明</th></tr></thead>
            <tbody>
              {trail.slice(0, 18).map((t) => (
                <tr key={t.id}>
                  <td>{t.kind}</td><td>{t.lba ?? "—"}</td><td>{t.from_phys ?? "—"}</td>
                  <td>{t.to_phys ?? "—"}</td><td>{t.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <p className="hint">
        红线：旧空11与新回填号不得同被一笔写脏；听原落空则终号=旧空且回填块保持空闲，听新回填则终号=回填号且旧空回备用。
        残留块才允许擦除回填，禁止用改取备顺序冒充加块。
      </p>
    </section>
  );
}
