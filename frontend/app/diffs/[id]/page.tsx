"use client";

import { useParams } from "next/navigation";
import Link from "next/link";
import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, isBusy, type BBox, type DiffResult } from "@/lib/api";
import DrawingViewer, { type Overlay } from "@/components/DrawingViewer";
import StatusBadge from "@/components/StatusBadge";

// One row in the change list. Each side may point at a box on its own drawing.
interface Change {
  id: string;
  group: string;
  text: string;
  kind: "added" | "removed" | "moved" | "changed";
  a?: { sheet: number; bbox: BBox };
  b?: { sheet: number; bbox: BBox };
}

export default function DiffPage() {
  const id = Number(useParams<{ id: string }>().id);
  const [sheet, setSheet] = useState(0);
  const [selected, setSelected] = useState<string | null>(null);
  const [focusA, setFocusA] = useState<BBox | null>(null);
  const [focusB, setFocusB] = useState<BBox | null>(null);

  const q = useQuery({
    queryKey: ["diff", id],
    queryFn: () => api.diff(id),
    refetchInterval: (qq) => (isBusy(qq.state.data?.status) ? 1500 : false),
  });
  const run = q.data;
  const changes = useMemo(() => (run?.result ? flatten(run.result) : []), [run?.result]);

  if (q.isLoading) return <div className="page">Loading…</div>;
  if (q.error || !run) return <div className="page error">{(q.error as Error)?.message ?? "Not found"}</div>;

  const sheetA = run.sheets_a?.find((s) => s.index === sheet) ?? run.sheets_a?.[0];
  const sheetB = run.sheets_b?.find((s) => s.index === sheet) ?? run.sheets_b?.[0];
  const nSheets = Math.max(run.sheets_a?.length ?? 0, run.sheets_b?.length ?? 0);

  const overlaysA: Overlay[] = changes.filter((c) => c.a && c.a.sheet === sheet)
    .map((c) => ({ id: c.id, bbox: c.a!.bbox, kind: c.kind === "added" ? "changed" : c.kind, label: c.text }));
  const overlaysB: Overlay[] = changes.filter((c) => c.b && c.b.sheet === sheet)
    .map((c) => ({ id: c.id, bbox: c.b!.bbox, kind: c.kind === "removed" ? "changed" : c.kind, label: c.text }));

  const pick = (cid: string) => {
    const c = changes.find((x) => x.id === cid);
    if (!c) return;
    setSelected(cid);
    const s = c.b?.sheet ?? c.a?.sheet;
    if (s != null && s !== sheet) setSheet(s);
    setFocusA(c.a ? [...c.a.bbox] as BBox : null);
    setFocusB(c.b ? [...c.b.bbox] as BBox : null);
    document.getElementById(`chg-${cid}`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  };

  const groups = ["Title block", "Parts list", "Callouts", "Geometry"];

  return (
    <div className="doc-page">
      <div className="doc-head">
        <div>
          <h1>
            <Link href={`/documents/${run.doc_a.id}`}>{run.doc_a.name}</Link>
            <span className="muted"> vs </span>
            <Link href={`/documents/${run.doc_b.id}`}>{run.doc_b.name}</Link>
          </h1>
          <StatusBadge status={run.status} job={run.job} />
        </div>
        {nSheets > 1 && (
          <div className="actions">
            {Array.from({ length: nSheets }, (_, i) => (
              <button key={i} className={i === sheet ? "tab active" : "tab"} onClick={() => setSheet(i)}>Sheet {i + 1}</button>
            ))}
          </div>
        )}
      </div>

      {run.status === "failed" && <div className="warn-box">The comparison failed: {run.job?.last_error}</div>}
      {isBusy(run.status) && <div className="page muted">Comparing… this page updates by itself.</div>}

      {run.result && (
        <div className="diff-body">
          <div className="diff-viewers">
            <div>
              <div className="viewer-caption">A · {run.doc_a.revision ? `Rev ${run.doc_a.revision}` : run.doc_a.name}</div>
              {sheetA ? <DrawingViewer sheet={sheetA} overlays={overlaysA} selected={selected} onSelect={pick} focus={focusA} />
                      : <div className="muted">No sheet {sheet + 1} in A</div>}
            </div>
            <div>
              <div className="viewer-caption">B · {run.doc_b.revision ? `Rev ${run.doc_b.revision}` : run.doc_b.name}</div>
              {sheetB ? <DrawingViewer sheet={sheetB} overlays={overlaysB} selected={selected} onSelect={pick} focus={focusB} />
                      : <div className="muted">No sheet {sheet + 1} in B</div>}
            </div>
          </div>

          <aside className="panel">
            <h3>Summary</h3>
            {run.result.summary.length ? (
              <ul className="summary">{run.result.summary.map((s, i) => <li key={i}>{s}</li>)}</ul>
            ) : <p className="muted">No differences found.</p>}
            <div className="legend">
              <span className="sw sw-added" /> added <span className="sw sw-removed" /> removed
              <span className="sw sw-moved" /> moved <span className="sw sw-changed" /> changed
            </div>
            {groups.map((g) => {
              const rows = changes.filter((c) => c.group === g);
              if (!rows.length) return null;
              return (
                <div key={g}>
                  <h3>{g} <span className="muted">({rows.length})</span></h3>
                  <ul className="changes">
                    {rows.map((c) => (
                      <li key={c.id} id={`chg-${c.id}`} className={selected === c.id ? "sel" : ""} onClick={() => pick(c.id)}>
                        <span className={`dot sw-${c.kind}`} />{c.text}
                      </li>
                    ))}
                  </ul>
                </div>
              );
            })}
          </aside>
        </div>
      )}
    </div>
  );
}

const fmt = (v: unknown) => (v == null || v === "" ? "(blank)" : String(v));

function flatten(r: DiffResult): Change[] {
  const out: Change[] = [];
  r.title_block.forEach((t, i) => out.push({
    id: `tb${i}`, group: "Title block", kind: "changed",
    text: `${t.field.replace("_", " ")}: ${fmt(t.before)} → ${fmt(t.after)}`,
    a: t.bbox_a && t.sheet_a != null ? { sheet: t.sheet_a, bbox: t.bbox_a } : undefined,
    b: t.bbox_b && t.sheet_b != null ? { sheet: t.sheet_b, bbox: t.bbox_b } : undefined,
  }));
  r.bom.changed.forEach((c, i) => out.push({
    id: `bc${i}`, group: "Parts list", kind: "changed",
    text: `Item ${c.item_b} ${c.part_number ?? ""}: ${c.changes.map((x) => `${x.field} ${fmt(x.before)} → ${fmt(x.after)}`).join(", ")}`,
    a: { sheet: c.sheet_a, bbox: c.bbox_a }, b: { sheet: c.sheet_b, bbox: c.bbox_b },
  }));
  r.bom.added.forEach((c, i) => out.push({
    id: `ba${i}`, group: "Parts list", kind: "added",
    text: `Added item ${c.item} ${c.part_number ?? ""} ${c.description ?? ""} × ${c.qty ?? "?"}`, b: { sheet: c.sheet, bbox: c.bbox },
  }));
  r.bom.removed.forEach((c, i) => out.push({
    id: `br${i}`, group: "Parts list", kind: "removed",
    text: `Removed item ${c.item} ${c.part_number ?? ""} ${c.description ?? ""}`, a: { sheet: c.sheet, bbox: c.bbox },
  }));
  r.bom.renumbered.forEach((c, i) => out.push({
    id: `bn${i}`, group: "Parts list", kind: "changed", text: `${c.part_number} renumbered ${c.before} → ${c.after}`,
  }));
  r.callouts.changed.forEach((c, i) => out.push({
    id: `cc${i}`, group: "Callouts", kind: "changed",
    text: `${c.before} → ${c.after}${c.detail ? ` (${c.detail})` : ""}`,
    a: { sheet: c.sheet_a, bbox: c.bbox_a }, b: { sheet: c.sheet_b, bbox: c.bbox_b },
  }));
  r.callouts.added.forEach((c, i) => out.push({
    id: `ca${i}`, group: "Callouts", kind: "added", text: `New ${c.kind}: ${c.text}`, b: { sheet: c.sheet, bbox: c.bbox },
  }));
  r.callouts.removed.forEach((c, i) => out.push({
    id: `cr${i}`, group: "Callouts", kind: "removed", text: `Removed ${c.kind}: ${c.text}`, a: { sheet: c.sheet, bbox: c.bbox },
  }));
  r.geometry.forEach((g, i) => {
    const kind = (["added", "removed", "moved"].includes(g.change) ? g.change : "changed") as Change["kind"];
    const size = g.bbox_mm ? ` ${Math.round(g.bbox_mm[2] - g.bbox_mm[0])}×${Math.round(g.bbox_mm[3] - g.bbox_mm[1])} mm` : "";
    out.push({
      id: `g${i}`, group: "Geometry", kind,
      text: `${g.change[0].toUpperCase()}${g.change.slice(1)} area${size}, sheet ${g.sheet + 1}`,
      a: g.bbox_a && g.change !== "added" ? { sheet: g.sheet, bbox: g.bbox_a } : undefined,
      b: g.bbox_b && g.change !== "removed" ? { sheet: g.sheet, bbox: g.bbox_b } : undefined,
    });
  });
  return out;
}
