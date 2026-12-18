"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, isBusy, type Doc } from "@/lib/api";
import StatusBadge from "@/components/StatusBadge";

export default function Home() {
  const qc = useQueryClient();
  const router = useRouter();
  const input = useRef<HTMLInputElement>(null);
  const [picked, setPicked] = useState<number[]>([]);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const docs = useQuery({
    queryKey: ["documents"],
    queryFn: api.documents,
    refetchInterval: (q) => (q.state.data?.some((d) => isBusy(d.status)) ? 1500 : false),
  });
  const diffs = useQuery({ queryKey: ["diffs"], queryFn: api.diffs });
  const samples = useQuery({ queryKey: ["samples"], queryFn: api.samples });

  const tryPair = useMutation({
    mutationFn: api.loadSample,
    onSuccess: (d) => router.push(`/diffs/${d.id}`),
    onError: (e: Error) => setError(e.message),
  });

  const upload = useMutation({
    mutationFn: async (files: File[]) => {
      for (const f of files) await api.upload(f);
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ["documents"] }),
    onError: (e: Error) => setError(e.message),
  });

  const compare = useMutation({
    mutationFn: () => api.createDiff(picked[0], picked[1]),
    onSuccess: (d) => router.push(`/diffs/${d.id}`),
    onError: (e: Error) => setError(e.message),
  });

  const toggle = (id: number) =>
    setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id].slice(-2)));

  const onFiles = (list: FileList | null) => {
    if (!list?.length) return;
    setError(null);
    upload.mutate(Array.from(list));
  };

  const byId = new Map((docs.data ?? []).map((d) => [d.id, d]));
  const a = byId.get(picked[0]);
  const b = byId.get(picked[1]);

  return (
    <div className="page">
      <div
        className={`dropzone${dragging ? " over" : ""}`}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          onFiles(e.dataTransfer.files);
        }}
        onClick={() => input.current?.click()}
      >
        <input ref={input} type="file" multiple hidden accept=".pdf,.svg,.dxf,.png,.jpg,.jpeg,.tif,.tiff"
               onChange={(e) => onFiles(e.target.files)} />
        <strong>{upload.isPending ? "Uploading…" : "Drop drawings here or click to choose"}</strong>
        <span className="muted">PDF, SVG, DXF, PNG, JPG or TIFF (scans and multi page files are fine)</span>
      </div>
      {!!samples.data?.length && (
        <div className="samples">
          <span className="muted">No files to hand? Try a sample pair (Rev A against Rev B):</span>
          {samples.data.map((p) => (
            <span key={p.key} className="sample">
              <button className="secondary" disabled={tryPair.isPending} onClick={() => tryPair.mutate(p.key)}>
                {p.label}
              </button>
              <a className="muted" href={`/api/samples/${p.key}/a`}>A</a>
              <a className="muted" href={`/api/samples/${p.key}/b`}>B</a>
            </span>
          ))}
        </div>
      )}
      {error && <p className="error">{error}</p>}

      <section>
        <div className="section-head">
          <h2>Drawings</h2>
          <div className="compare-bar">
            <span className="muted">
              {picked.length < 2 ? "Tick two drawings to compare them" : `Compare ${a?.name} (old) with ${b?.name} (new)`}
            </span>
            <button disabled={picked.length !== 2 || compare.isPending} onClick={() => compare.mutate()}>
              Compare
            </button>
          </div>
        </div>
        <table className="grid">
          <thead>
            <tr>
              <th />
              <th>Name</th>
              <th>Part no.</th>
              <th>Rev</th>
              <th>Type</th>
              <th>Status</th>
              <th>Uploaded</th>
            </tr>
          </thead>
          <tbody>
            {(docs.data ?? []).map((d: Doc) => (
              <tr key={d.id} className={picked.includes(d.id) ? "picked" : ""}>
                <td>
                  <input type="checkbox" checked={picked.includes(d.id)} onChange={() => toggle(d.id)}
                         disabled={!(d.status === "done" || d.status === "partial")} />
                  {picked.indexOf(d.id) >= 0 && <span className="pick-tag">{picked.indexOf(d.id) === 0 ? "A" : "B"}</span>}
                </td>
                <td><Link href={`/documents/${d.id}`}>{d.name}</Link></td>
                <td>{d.part_number ?? "–"}</td>
                <td>{d.revision ?? "–"}</td>
                <td>{d.file_type}</td>
                <td><StatusBadge status={d.status} job={d.job} /></td>
                <td className="muted">{new Date(d.created_at).toLocaleString()}</td>
              </tr>
            ))}
            {docs.data?.length === 0 && (
              <tr><td colSpan={7} className="muted">Nothing here yet. Upload a drawing or try one of the sample pairs above.</td></tr>
            )}
          </tbody>
        </table>
      </section>

      {!!diffs.data?.length && (
        <section>
          <h2>Comparisons</h2>
          <ul className="diff-list">
            {diffs.data.map((d) => (
              <li key={d.id}>
                <Link href={`/diffs/${d.id}`}>{d.doc_a.name} → {d.doc_b.name}</Link>{" "}
                <StatusBadge status={d.status} job={d.job} />
                {d.summary && <span className="muted"> {d.summary.length} findings</span>}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
