import React, { useCallback, useEffect, useMemo, useState } from "react";

async function api(path, opts) {
  const r = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!r.ok) {
    const t = await r.text();
    throw new Error(t || r.statusText);
  }
  return r.json();
}

function Lamp({ ok, label }) {
  const cls = ok == null ? "lamp" : ok ? "lamp ok" : "lamp bad";
  const text = ok == null ? "未跑" : ok ? "过" : "红";
  return (
    <span className={cls}>
      <i />
      {label ? `${label}·${text}` : text}
    </span>
  );
}

function Meter({ title, value, ok, ratio }) {
  const cls = ["meter", ok == null ? "idle" : ok ? "ok" : "bad"].join(" ");
  const width = Math.max(0, Math.min(100, (ratio ?? (ok ? 1 : 0.15)) * 100));
  return (
    <div className={cls}>
      <div className="lab-row">
        <span>{title}</span>
        <Lamp ok={ok} />
      </div>
      <div className="val">{value ?? "—"}</div>
      <div className="bar">
        <i style={{ width: `${width}%` }} />
      </div>
    </div>
  );
}

function wavePath(samples) {
  if (!samples?.length) return "";
  let max = 1e-9;
  for (const s of samples) max = Math.max(max, Math.abs(s.位移 || 0));
  const w = 640;
  const h = 140;
  const mid = h / 2;
  return samples
    .map((s, i) => {
      const x = (i / Math.max(1, samples.length - 1)) * w;
      const y = mid - ((s.位移 || 0) / max) * (h * 0.42);
      return `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
}

export default function App() {
  const [status, setStatus] = useState(null);
  const [catalog, setCatalog] = useState({ 工况: [], 演练: [] });
  const [caseId, setCaseId] = useState("sine_safe");
  const [drillId, setDrillId] = useState("drill_stable");
  const [last, setLast] = useState(null);
  const [gates, setGates] = useState(null);
  const [exportText, setExportText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [drillResult, setDrillResult] = useState(null);
  const [evidence, setEvidence] = useState({ 红态: null, 绿态: null });
  const [evidenceLog, setEvidenceLog] = useState([]);

  const currentCase = useMemo(
    () => (catalog.工况 || []).find((c) => c.编号 === caseId),
    [catalog, caseId],
  );
  // 只认当前所选工况自己的结果；工况不匹配时一律不落屏，杜绝跨工况串扰。
  const rawSolve = last?.最近求解;
  const solve = rawSolve && rawSolve.工况编号 === caseId ? rawSolve : null;
  const rawAsan = last?.最近安检;
  const asan = rawAsan && rawAsan.工况编号 === caseId ? rawAsan : null;
  const samples = solve?.位移抽样 || [];
  const path = useMemo(() => wavePath(samples), [samples]);

  const loadCase = useCallback(async (cid) => {
    const [lt, ex] = await Promise.all([
      api(`/api/last?case=${encodeURIComponent(cid)}`),
      api(`/api/export?case=${encodeURIComponent(cid)}`),
    ]);
    setLast(lt);
    setGates(lt.门闩);
    setExportText(ex.文本 || "");
  }, []);

  const refresh = useCallback(
    async (cid = caseId) => {
      setErr("");
      const [st, cat] = await Promise.all([api("/api/status"), api("/api/catalog")]);
      setStatus(st);
      setCatalog(cat);
      await loadCase(cid);
    },
    [caseId, loadCase],
  );

  const loadEvidence = useCallback(async () => {
    const r = await api("/api/evidence");
    setEvidenceLog(r.凭证 || []);
  }, []);

  useEffect(() => {
    refresh().catch((e) => setErr(String(e.message || e)));
    loadEvidence().catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const pickCase = async (cid) => {
    setCaseId(cid);
    setErr("");
    try {
      // 切册时同步落选中态，再按该工况自身快照回读；不沿用上一工况的任何读数。
      const r = await api("/api/select", {
        method: "POST",
        body: JSON.stringify({ 编号: cid }),
      });
      setLast({ 最近求解: r.最近求解, 最近安检: r.最近安检 });
      setGates(r.门闩);
      await refresh(cid);
    } catch (e) {
      setErr(String(e.message || e));
    }
  };

  const runSolve = async () => {
    setBusy(true);
    setErr("");
    try {
      const r = await api("/api/solve", {
        method: "POST",
        body: JSON.stringify({ 编号: caseId }),
      });
      setLast({ 最近求解: r.最近求解, 最近安检: r.最近安检 });
      setGates(r.门闩);
      await refresh(caseId);
    } catch (e) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  };

  const runAsan = async () => {
    setBusy(true);
    setErr("");
    try {
      const r = await api("/api/asan", {
        method: "POST",
        body: JSON.stringify({ 编号: caseId }),
      });
      setLast({ 最近求解: r.最近求解, 最近安检: r.最近安检 });
      setGates(r.门闩);
      await refresh(caseId);
    } catch (e) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  };

  const runDrill = async () => {
    setBusy(true);
    setErr("");
    try {
      const r = await api("/api/drill", {
        method: "POST",
        body: JSON.stringify({ 编号: drillId }),
      });
      setDrillResult(r);
      await refresh(caseId);
    } catch (e) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  };

  const writeEvidence = async (label) => {
    setBusy(true);
    setErr("");
    try {
      const r = await api("/api/evidence", {
        method: "POST",
        body: JSON.stringify({ 编号: caseId, 标签: label }),
      });
      setEvidence((s) => ({ ...s, [label]: r }));
      setExportText(r.文本 || "");
      await loadEvidence();
    } catch (e) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  };

  const g = gates || {};
  const cflRatio = solve?.稳定比 != null ? Math.min(1, Number(solve.稳定比) / 1.2) : 0;
  const driftRatio =
    solve?.能量漂移 != null ? Math.min(1, 1 - Math.min(1, Number(solve.能量漂移) * 8)) : 0;
  const errRatio =
    solve?.最大对照误差 != null
      ? Math.min(1, 1 - Math.min(1, Number(solve.最大对照误差) * 40))
      : 0;

  const titleMismatch =
    solve && status?.当前工况 && status.当前工况.编号 !== solve.工况编号;

  return (
    <div className="lab">
      <aside className="rail">
        <div className="rail-brand">
          <strong>弦笼</strong>
          <em>波动求解实验台</em>
        </div>

        <h3>弦册</h3>
        <ul className="case-list">
          {(catalog.工况 || []).map((c) => (
            <li key={c.编号}>
              <button
                type="button"
                className={caseId === c.编号 ? "on" : ""}
                onClick={() => pickCase(c.编号)}
              >
                <span className="t">{c.标题}</span>
                <span className="s">
                  {c.边界} · {c.说明}
                </span>
              </button>
            </li>
          ))}
        </ul>

        <div className="rail-actions">
          <button type="button" className="primary" disabled={busy} onClick={runSolve}>
            推进求解
          </button>
          <button type="button" className="ghost" disabled={busy} onClick={runAsan}>
            净化安检
          </button>
          <button
            type="button"
            className="ghost"
            disabled={busy}
            onClick={() => refresh(caseId).catch((e) => setErr(String(e.message || e)))}
          >
            重读弦况
          </button>
        </div>

        <div className="rail-actions">
          <button type="button" className="ghost" disabled={busy} onClick={() => writeEvidence("红态")}>
            导出红态凭证
          </button>
          <button type="button" className="ghost" disabled={busy} onClick={() => writeEvidence("绿态")}>
            导出绿态凭证
          </button>
        </div>

        <div className="rail-meta">
          求解 {status?.求解次数 ?? 0} · 安检 {status?.安检次数 ?? 0} · 演练{" "}
          {status?.演练次数 ?? 0}
          <br />
          当前生效：{status?.当前工况?.标题 || "—"}（{status?.当前工况?.边界 || "—"}）
          <br />
          普通二进制 {status?.普通二进制就绪 ? "就绪" : "缺"} · 净化二进制{" "}
          {status?.净化二进制就绪 ? "就绪" : "缺"}
        </div>
      </aside>

      <main className="bench">
        <div className="bench-head">
          <div>
            <h2>{currentCase?.标题 || "未选工况"}</h2>
            <p>
              {currentCase?.说明 || "从左侧弦册点选一条弦。"}
              {currentCase?.边界 ? ` · 边界：${currentCase.边界}` : ""}
            </p>
          </div>
          <div className="bench-actions">
            <button
              type="button"
              className="ghost"
              disabled={busy}
              onClick={async () => {
                const ex = await api(`/api/export?case=${encodeURIComponent(caseId)}`);
                setExportText(ex.文本 || "");
              }}
            >
              写出弦况摘要
            </button>
          </div>
        </div>

        {err ? <div className="err">{err}</div> : null}
        {titleMismatch ? (
          <div className="err">
            当前选中工况与后端生效工况不一致：页面 {solve.工况编号} / 后端{" "}
            {status.当前工况.编号}
          </div>
        ) : null}

        <div className="string-stage">
          <div className="cap">
            <span>弦床 · 位移轮廓</span>
            <span>
              {solve
                ? `工况 ${solve.工况编号} · 边界 ${solve.边界 || "—"} · 抽样 ${samples.length}`
                : "尚未推进"}
            </span>
          </div>
          <svg className="wave-svg" viewBox="0 0 640 140" preserveAspectRatio="none">
            <line className="axis" x1="0" y1="70" x2="640" y2="70" />
            {path ? <path d={path} /> : null}
          </svg>
        </div>

        {samples.length ? (
          <div className="sample-strip">
            {samples.slice(0, 12).map((s) => (
              <div key={s.序号}>
                #{s.序号}
                <b>{Number(s.位移).toFixed(4)}</b>
              </div>
            ))}
          </div>
        ) : (
          <div className="note">弦床空闲。选定工况后点「推进求解」，轮廓与抽样会落在这里。</div>
        )}

        <div className="note">{solve?.摘要 || status?.说明 || ""}</div>
      </main>

      <aside className="gates">
        <h3>闸列</h3>
        <Meter
          title="稳定比"
          value={solve?.稳定比 != null ? Number(solve.稳定比).toFixed(4) : null}
          ok={solve ? !!solve.稳定比通过 : null}
          ratio={solve ? (solve.稳定比通过 ? 0.85 : cflRatio) : 0}
        />
        <Meter
          title="能量漂移"
          value={solve?.能量漂移 != null ? Number(solve.能量漂移).toFixed(5) : null}
          ok={solve ? !!solve.能量通过 : null}
          ratio={solve ? (solve.能量通过 ? Math.max(0.35, driftRatio) : 0.2) : 0}
        />
        <Meter
          title="对照误差"
          value={solve?.最大对照误差 != null ? Number(solve.最大对照误差).toFixed(6) : null}
          ok={solve ? !!solve.对照通过 : null}
          ratio={solve ? (solve.对照通过 ? Math.max(0.4, errRatio) : 0.18) : 0}
        />
        <Meter
          title="内存安检"
          value={asan ? (asan.安检净 ? "净" : "红") : null}
          ok={asan ? !!asan.安检净 : null}
          ratio={asan ? (asan.安检净 ? 1 : 0.25) : 0}
        />
        <Meter
          title="求解耗时"
          value={
            solve?.耗时毫秒 != null
              ? `${Number(solve.耗时毫秒).toFixed(1)} ms`
              : null
          }
          ok={g.求解耗时 ? !!g.求解耗时.通过 : solve ? !!solve.耗时通过 : null}
          ratio={solve ? 0.7 : 0}
        />
        <div
          className="note"
          style={{ background: "transparent", color: "#93a0b8", borderColor: "#3a7a5c" }}
        >
          {asan?.安检说明 || "安检未跑。闸列与弦床同轮对照。"}
        </div>
      </aside>

      <footer className="foot">
        <section>
          <h3>演练条</h3>
          <div className="drill-row">
            <select value={drillId} onChange={(e) => setDrillId(e.target.value)}>
              {(catalog.演练 || []).map((d) => (
                <option key={d.编号} value={d.编号}>
                  {d.标题}
                </option>
              ))}
            </select>
            <div className="foot-actions">
              <button type="button" className="primary" disabled={busy} onClick={runDrill}>
                跑演练
              </button>
            </div>
          </div>
          <p className="note" style={{ margin: 0 }}>
            {(catalog.演练 || []).find((d) => d.编号 === drillId)?.说明 || ""}
          </p>
          {drillResult ? (
            <>
              <p className="note" style={{ marginTop: "0.5rem" }}>
                「{drillResult.演练?.标题}」·工况{" "}
                {drillResult.求解?.工况编号 || "—"} · {drillResult.演练通过 ? "通过" : "未过"}
              </p>
              <ul className="checks">
                {(drillResult.核对 || []).map((k) => (
                  <li key={k.项} className={k.通过 ? "ok" : "bad"}>
                    {k.项}:{k.通过 ? "过" : "红"}
                  </li>
                ))}
              </ul>
            </>
          ) : null}
        </section>
        <section>
          <h3>弦况摘要</h3>
          <pre>{exportText || "摘要空。求解或写出后显示纯文本行。"}</pre>
          {evidence.红态 || evidence.绿态 ? (
            <p className="note" style={{ margin: "0.35rem 0 0" }}>
              红态凭证：{evidence.红态?.时刻 || "—"}（{evidence.红态?.工况标题 || "—"}）
              <br />
              绿态凭证：{evidence.绿态?.时刻 || "—"}（{evidence.绿态?.工况标题 || "—"}）
            </p>
          ) : null}
          {evidenceLog.length ? (
            <p className="note" style={{ margin: "0.35rem 0 0", opacity: 0.75 }}>
              已留存凭证 {evidenceLog.length} 份 · 末件 {evidenceLog[evidenceLog.length - 1]?.时刻}
            </p>
          ) : null}
        </section>
      </footer>
    </div>
  );
}
