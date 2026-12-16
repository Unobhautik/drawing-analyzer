"use client";

import Link from "next/link";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

const EMPTY = { part_number: "", material: "", parent: "", q: "", revision: "" };

export default function PartsPage() {
  const [form, setForm] = useState(EMPTY);
  const [params, setParams] = useState(EMPTY);
  const res = useQuery({ queryKey: ["bom", params], queryFn: () => api.searchBom({ ...params, limit: "200" }) });

  const field = (k: keyof typeof EMPTY, label: string, ph: string) => (
    <label>
      {label}
      <input value={form[k]} placeholder={ph} onChange={(e) => setForm({ ...form, [k]: e.target.value })} />
    </label>
  );

  return (
    <div className="page">
      <h1>Parts across all drawings</h1>
      <p className="muted">Search every extracted parts list. Part number and material match partially, parent takes an item number.</p>
      <form className="search" onSubmit={(e) => { e.preventDefault(); setParams(form); }}>
        {field("part_number", "Part number", "e.g. BR-1042")}
        {field("material", "Material", "e.g. steel")}
        {field("parent", "Parent item", "e.g. 2")}
        {field("revision", "Revision", "e.g. B")}
        {field("q", "Any text", "washer")}
        <button type="submit">Search</button>
        <button type="button" className="link" onClick={() => { setForm(EMPTY); setParams(EMPTY); }}>Clear</button>
      </form>
      {res.error && <p className="error">{(res.error as Error).message}</p>}
      {res.data && (
        <>
          <p className="muted">{res.data.total} rows{res.data.total > res.data.items.length ? `, showing ${res.data.items.length}` : ""}</p>
          <table className="grid">
            <thead>
              <tr><th>Drawing</th><th>Rev</th><th>Item</th><th>Parent</th><th>Part no.</th><th>Description</th><th>Qty</th><th>Material</th></tr>
            </thead>
            <tbody>
              {res.data.items.map((r) => (
                <tr key={r.id}>
                  <td><Link href={`/documents/${r.document_id}`}>{r.document?.name ?? r.document_id}</Link></td>
                  <td>{r.document?.revision ?? ""}</td>
                  <td>{r.item}</td>
                  <td>{r.parent_item ?? ""}</td>
                  <td>{r.part_number}{r.corrected && <span className="corrected-tag" title="Corrected by hand">edited</span>}</td>
                  <td>{r.description}</td>
                  <td>{r.qty}</td>
                  <td>{r.material}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}
