"use client";

import { useParams } from "next/navigation";
import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, isBusy, type BBox, type DocDetail } from "@/lib/api";
import DrawingViewer, { type Overlay } from "@/components/DrawingViewer";
import EditableValue from "@/components/EditableValue";
import StatusBadge from "@/components/StatusBadge";

type Tab = "title" | "bom" | "callouts" | "history";
const LABELS: Record<string, string> = {
  part_number: "Part number", revision: "Revision", material: "Material", scale: "Scale", units: "Units",
  drawn_by: "Drawn by", date: "Date", title: "Title", sheet: "Sheet", finish: "Finish", checked: "Checked",
  company: "Company",
};
const ORDER = ["part_number", "revision", "title", "material", "scale", "units", "drawn_by", "date"];

export default function DocumentPage() {
  const id = Number(useParams<{ id: string }>().id);
  const qc = useQueryClient();
  const [sheetIdx, setSheetIdx] = useState(0);
  const [tab, setTab] = useState<Tab>("title");
  const [selected, setSelected] = useState<string | null>(null);
  const [focus, setFocus] = useState<BBox | null>(null);
  const [layers, setLayers] = useState({ title: true, bom: true, callouts: true });

  const doc = useQuery({
    queryKey: ["document", id],
    queryFn: () => api.document(id),
    refetchInterval: (q) => (isBusy(q.state.data?.status) ? 1500 : false),
  });
  const audit = useQuery({ queryKey: ["audit", id], queryFn: () => api.audit(id), enabled: tab === "history" });
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["document", id] });
    qc.invalidateQueries({ queryKey: ["audit", id] });
  };
  const reprocess = useMutation({ mutationFn: () => api.reprocess(id), onSuccess: refresh });
  const retry = useMutation({ mutationFn: (jobId: number) => api.retryJob(jobId), onSuccess: refresh });

  const d = doc.data;
  const overlays = useMemo(() => (d ? buildOverlays(d, sheetIdx, layers) : []), [d, sheetIdx, layers]);

  if (doc.isLoading) return <div className="page">Loading…</div>;
  if (doc.error || !d) return <div className="page error">{(doc.error as Error)?.message ?? "Not found"}</div>;

  const sheet = d.sheets.find((s) => s.index === sheetIdx) ?? d.sheets[0];
  const select = (key: string, sheetNo: number | null | undefined, bbox: BBox | null | undefined) => {
    setSelected(key);
    if (sheetNo != null && sheetNo !== sheetIdx) setSheetIdx(sheetNo);
    if (bbox) setFocus([...bbox] as BBox);
  };
  const onOverlay = (key: string) => {
    setSelected(key);
    const t = key.split(":")[0];
    setTab(t === "tb" ? "title" : t === "bom" ? "bom" : "callouts");
    document.getElementById(`row-${key}`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  };

  const fields = [...d.title_block].sort((a, b) => rank(a.key) - rank(b.key));

  return (
    <div className="doc-page">
      <div className="doc-head">
        <div>
          <h1>{d.name}</h1>
          <span className="muted">
            {d.filename} · {d.file_type} · {d.sheets.length} sheet{d.sheets.length === 1 ? "" : "s"}
          </span>{" "}
          <StatusBadge status={d.status} job={d.job} />
        </div>
        <div className="actions">
          {d.job?.status === "failed" && <button onClick={() => retry.mutate(d.job!.id)}>Retry</button>}
          <button className="secondary" disabled={isBusy(d.status)} onClick={() => reprocess.mutate()}>Run extraction again</button>
          <a className="button secondary" href={`/api/documents/${id}/file`}>Original file</a>
        </div>
      </div>
      {d.warnings?.length > 0 && <div className="warn-box">{d.warnings.join(". ")}</div>}
      {d.job?.status === "parked" && (
        <div className="warn-box">The AI providers are rate limited. The job resumes by itself at {new Date(d.job.run_after).toLocaleTimeString()}.</div>
      )}

      {sheet ? (
        <div className="doc-body">
          <div className="doc-left">
            <div className="toolbar">
              {d.sheets.length > 1 && d.sheets.map((s) => (
                <button key={s.index} className={s.index === sheet.index ? "tab active" : "tab"} onClick={() => setSheetIdx(s.index)}>
                  Sheet {s.index + 1}
                </button>
              ))}
              <span className="spacer" />
              {(["title", "bom", "callouts"] as const).map((k) => (
                <label key={k} className="layer">
                  <input type="checkbox" checked={layers[k]} onChange={() => setLayers({ ...layers, [k]: !layers[k] })} />
                  {k === "title" ? "Title block" : k === "bom" ? "Parts list" : "Callouts"}
                </label>
              ))}
            </div>
            <DrawingViewer sheet={sheet} overlays={overlays} selected={selected} onSelect={onOverlay} focus={focus} />
          </div>

          <aside className="panel">
            <div className="tabs">
              <button className={tab === "title" ? "active" : ""} onClick={() => setTab("title")}>Title block</button>
              <button className={tab === "bom" ? "active" : ""} onClick={() => setTab("bom")}>Parts list ({d.bom.length})</button>
              <button className={tab === "callouts" ? "active" : ""} onClick={() => setTab("callouts")}>Callouts ({d.callouts.length})</button>
              <button className={tab === "history" ? "active" : ""} onClick={() => setTab("history")}>History</button>
            </div>

            {tab === "title" && (
              <table className="kv">
                <tbody>
                  {fields.map((f) => (
                    <tr key={f.id} id={`row-tb:${f.id}`} className={selected === `tb:${f.id}` ? "sel" : ""}
                        onClick={() => select(`tb:${f.id}`, f.sheet, f.bbox)}>
                      <th>{LABELS[f.key] ?? f.key}</th>
                      <td>
                        <EditableValue value={f.value} aiValue={f.ai_value} corrected={f.corrected}
                                       onSave={(v, r) => api.editField(f.id, v || null, r).then(refresh)} />
                        <Source method={f.method} confidence={f.confidence} sheet={f.sheet} />
                      </td>
                    </tr>
                  ))}
                  {ORDER.filter((k) => !d.title_block.some((f) => f.key === k)).map((k) => (
                    <tr key={k}><th>{LABELS[k]}</th><td className="muted">not found</td></tr>
                  ))}
                </tbody>
              </table>
            )}

            {tab === "bom" && (
              <table className="grid small">
                <thead>
                  <tr><th>Item</th><th>Part no.</th><th>Description</th><th>Qty</th><th>Material</th></tr>
                </thead>
                <tbody>
                  {d.bom.map((r) => (
                    <tr key={r.id} id={`row-bom:${r.id}`} className={selected === `bom:${r.id}` ? "sel" : ""}
                        onClick={() => select(`bom:${r.id}`, r.sheet, r.bbox)}>
                      <td style={{ paddingLeft: r.parent_item ? 18 : 6 }}>{r.item}</td>
                      <td><EditableValue value={r.part_number} aiValue={str(r.ai_values.part_number)} corrected={r.part_number !== r.ai_values.part_number}
                                         onSave={(v, why) => api.editBom(r.id, { part_number: v || null }, why).then(refresh)} /></td>
                      <td><EditableValue value={r.description} aiValue={str(r.ai_values.description)} corrected={r.description !== r.ai_values.description}
                                         onSave={(v, why) => api.editBom(r.id, { description: v || null }, why).then(refresh)} /></td>
                      <td><EditableValue numeric value={r.qty == null ? null : String(r.qty)} aiValue={str(r.ai_values.qty)} corrected={r.qty !== r.ai_values.qty}
                                         onSave={(v, why) => api.editBom(r.id, { qty: v === "" ? null : Number(v) }, why).then(refresh)} /></td>
                      <td><EditableValue value={r.material} aiValue={str(r.ai_values.material)} corrected={r.material !== r.ai_values.material}
                                         onSave={(v, why) => api.editBom(r.id, { material: v || null }, why).then(refresh)} /></td>
                    </tr>
                  ))}
                  {d.bom.length === 0 && <tr><td colSpan={5} className="muted">No parts list found on this drawing.</td></tr>}
                </tbody>
              </table>
            )}

            {tab === "callouts" && (
              <table className="grid small">
                <thead><tr><th>Kind</th><th>Text</th><th>Value</th><th>Sheet</th></tr></thead>
                <tbody>
                  {d.callouts.map((c) => (
                    <tr key={c.id} id={`row-co:${c.id}`} className={selected === `co:${c.id}` ? "sel" : ""}
                        onClick={() => select(`co:${c.id}`, c.sheet, c.bbox)}>
                      <td><span className={`chip chip-${c.kind}`}>{c.kind}</span></td>
                      <td><EditableValue value={c.text} aiValue={c.ai_text} corrected={c.corrected}
                                         onSave={(v, why) => api.editCallout(c.id, v, why).then(refresh)} /></td>
                      <td className="muted">{describe(c)}</td>
                      <td className="muted">{c.sheet + 1}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}

            {tab === "history" && (
              <table className="grid small">
                <thead><tr><th>When</th><th>Who</th><th>Change</th><th>Reason</th></tr></thead>
                <tbody>
                  {(audit.data ?? []).map((a) => (
                    <tr key={a.id}>
                      <td className="muted">{new Date(a.created_at).toLocaleString()}</td>
                      <td>{a.user}</td>
                      <td>{a.entity.replace("_", " ")} {a.field}: <s>{a.old_value ?? "–"}</s> → <b>{a.new_value ?? "–"}</b></td>
                      <td className="muted">{a.reason}</td>
                    </tr>
                  ))}
                  {audit.data?.length === 0 && <tr><td colSpan={4} className="muted">No corrections yet.</td></tr>}
                </tbody>
              </table>
            )}
          </aside>
        </div>
      ) : (
        <div className="page muted">{isBusy(d.status) ? "Processing… the viewer appears once the sheets are rendered." : "No sheets."}</div>
      )}
    </div>
  );
}

function rank(k: string) {
  const i = ORDER.indexOf(k);
  return i < 0 ? 99 : i;
}

function str(v: unknown) {
  return v == null ? null : String(v);
}

function describe(c: { nominal: number | null; tol_plus: number | null; tol_minus: number | null; count: number | null }) {
  if (c.nominal == null) return "";
  let s = `${c.count ? c.count + " × " : ""}${c.nominal}`;
  if (c.tol_plus != null || c.tol_minus != null)
    s += c.tol_plus === c.tol_minus ? ` ±${c.tol_plus}` : ` +${c.tol_plus ?? 0}/−${c.tol_minus ?? 0}`;
  return s;
}

function Source({ method, confidence, sheet }: { method: string; confidence: number; sheet: number | null }) {
  return (
    <span className="source" title="Where this value came from">
      {method} · {Math.round(confidence * 100)}%{sheet != null ? ` · sheet ${sheet + 1}` : ""}
    </span>
  );
}

function buildOverlays(d: DocDetail, sheet: number, layers: { title: boolean; bom: boolean; callouts: boolean }): Overlay[] {
  const out: Overlay[] = [];
  if (layers.title)
    for (const f of d.title_block)
      if (f.bbox && f.sheet === sheet) out.push({ id: `tb:${f.id}`, bbox: f.bbox, kind: "title", label: `${LABELS[f.key] ?? f.key}: ${f.value ?? ""}` });
  if (layers.bom)
    for (const r of d.bom) {
      if (r.sheet === sheet) out.push({ id: `bom:${r.id}`, bbox: r.bbox, kind: "bom", label: `Item ${r.item} ${r.part_number ?? ""} × ${r.qty ?? "?"}` });
      if (r.balloon && r.balloon.sheet === sheet) out.push({ id: `bom:${r.id}`, bbox: r.balloon.bbox, kind: "balloon", label: `Item ${r.item}` });
    }
  if (layers.callouts)
    for (const c of d.callouts)
      if (c.sheet === sheet && c.kind !== "balloon") out.push({ id: `co:${c.id}`, bbox: c.bbox, kind: c.kind, label: c.text });
  return out;
}
