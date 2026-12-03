import React, { useEffect, useState } from "react";
import { api } from "../api";

export default function Rules() {
  const [row, setRow] = useState(null);
  const [err, setErr] = useState("");

  const load = () => api("/块规").then(setRow).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, []);

  const save = async (patch) => {
    setErr("");
    try {
      const next = await api("/块规", { method: "POST", body: JSON.stringify(patch) });
      setRow(next);
    } catch (e) {
      setErr(e.message);
    }
  };

  if (!row) return <section className="sheet"><h2>块规</h2>{err && <p className="err">{err}</p>}</section>;

  return (
    <section className="sheet">
      <h2>块规</h2>
      {err && <p className="err">{err}</p>}
      <div className="card">
        <p>取备顺序 · {row.pick}</p>
        <p>耗尽策略 · {row.exhausted}</p>
        <p>软错阈值 · {row.soft_limit}</p>
        <p>擦除时机 · {row.scrub}</p>
        <p>磨损阈值 · {row.wear_limit}</p>
        <p>补写选块 · <b style={{ color: "var(--brass)" }}>{row.rewrite_policy || "听原落空"}</b>（一次只听一种）</p>
        <div className="form-line">
          <button className="ghost" onClick={() => save({ pick: row.pick === "最小空闲号" ? "最大空闲号" : "最小空闲号" })}>切换取备顺序</button>
          <button className="ghost" onClick={() => save({ exhausted: row.exhausted === "拒写" ? "挤掉最大逻辑号" : "拒写" })}>切换耗尽策略</button>
          <button className="ghost" onClick={() => save({ scrub: row.scrub === "入队擦" ? "立刻擦" : "入队擦" })}>切换擦除时机</button>
          <button className="ghost" onClick={() => save({ rewrite_policy: (row.rewrite_policy || "听原落空") === "听原落空" ? "听新回填" : "听原落空" })}>切换补写选块</button>
        </div>
        <p className="hint">取备顺序只管半截/迁写选备用块，不能冒充擦除回填加块。</p>
      </div>
    </section>
  );
}
