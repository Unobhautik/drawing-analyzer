export type BBox = [number, number, number, number];

export interface Job {
  id: number;
  kind: string;
  status: string;
  attempts: number;
  progress: { sheets?: number; sheets_done?: number };
  run_after: string;
  last_error: string | null;
}

export interface Doc {
  id: number;
  name: string;
  filename: string;
  file_type: string;
  status: string;
  part_number: string | null;
  revision: string | null;
  warnings: string[];
  size_bytes: number;
  created_at: string;
  job: Job | null;
}

export interface SheetInfo {
  index: number;
  kind: string;
  width: number;
  height: number;
  units: string;
  mm_per_unit: number;
  render_scale: number;
  image_width: number;
  image_height: number;
  dzi_url: string;
}

export interface TitleField {
  id: number;
  key: string;
  value: string | null;
  ai_value: string | null;
  sheet: number | null;
  bbox: BBox | null;
  method: string;
  confidence: number;
  source_ref: string | null;
  corrected: boolean;
}

export interface BomRow {
  id: number;
  document_id: number;
  item: string;
  parent_id: number | null;
  parent_item: string | null;
  part_number: string | null;
  description: string | null;
  qty: number | null;
  material: string | null;
  ai_values: Record<string, unknown>;
  sheet: number;
  bbox: BBox;
  balloon: { sheet: number; bbox: BBox } | null;
  method: string;
  confidence: number;
  corrected: boolean;
  document?: { id: number; name: string; part_number: string | null; revision: string | null };
}

export interface CalloutRow {
  id: number;
  kind: string;
  text: string;
  ai_text: string;
  nominal: number | null;
  tol_plus: number | null;
  tol_minus: number | null;
  count: number | null;
  sheet: number;
  bbox: BBox;
  anchor: [number, number] | null;
  method: string;
  confidence: number;
  corrected: boolean;
}

export interface DocDetail extends Doc {
  sheets: SheetInfo[];
  title_block: TitleField[];
  bom: BomRow[];
  callouts: CalloutRow[];
}

export interface AuditRow {
  id: number;
  entity: string;
  entity_id: number;
  field: string;
  old_value: string | null;
  new_value: string | null;
  user: string;
  reason: string | null;
  created_at: string;
}

export interface GeoChange {
  sheet: number;
  change: string;
  method: string;
  bbox_mm?: BBox;
  bbox_a?: BBox;
  bbox_b?: BBox;
  before?: number;
  after?: number;
}

export interface DiffResult {
  title_block: { field: string; before: string | null; after: string | null; bbox_a: BBox | null; sheet_a: number | null; bbox_b: BBox | null; sheet_b: number | null }[];
  bom: {
    changed: { item_a: string; item_b: string; part_number: string | null; changes: { field: string; before: unknown; after: unknown }[]; sheet_a: number; bbox_a: BBox; sheet_b: number; bbox_b: BBox }[];
    added: { item: string; part_number: string | null; description: string | null; qty: number | null; sheet: number; bbox: BBox }[];
    removed: { item: string; part_number: string | null; description: string | null; qty: number | null; sheet: number; bbox: BBox }[];
    renumbered: { part_number: string; before: string; after: string }[];
  };
  callouts: {
    changed: { kind: string; before: string; after: string; detail: string; sheet_a: number; bbox_a: BBox; sheet_b: number; bbox_b: BBox }[];
    added: { kind: string; text: string; sheet: number; bbox: BBox }[];
    removed: { kind: string; text: string; sheet: number; bbox: BBox }[];
  };
  geometry: GeoChange[];
  summary: string[];
}

export interface DiffRun {
  id: number;
  status: string;
  created_at: string;
  summary: string[] | null;
  doc_a: Doc;
  doc_b: Doc;
  job: Job | null;
  result?: DiffResult | null;
  sheets_a?: SheetInfo[];
  sheets_b?: SheetInfo[];
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, init);
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body.detail) msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {}
    throw new Error(msg);
  }
  if (res.status === 204) return undefined as T;
  return res.json();
}

const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "content-type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  documents: () => req<Doc[]>("/api/documents"),
  document: (id: number) => req<DocDetail>(`/api/documents/${id}`),
  upload: (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return req<Doc>("/api/documents", { method: "POST", body: fd });
  },
  reprocess: (id: number) => req<Doc>(`/api/documents/${id}/reprocess`, { method: "POST" }),
  remove: (id: number) => req<void>(`/api/documents/${id}`, { method: "DELETE" }),
  retryJob: (id: number) => req<Job>(`/api/jobs/${id}/retry`, { method: "POST" }),
  audit: (id: number) => req<AuditRow[]>(`/api/documents/${id}/audit`),
  editField: (id: number, value: string | null, reason?: string) =>
    req<TitleField>(`/api/title-block/${id}`, json("PATCH", { value, reason, user: currentUser() })),
  editBom: (id: number, patch: Partial<BomRow>, reason?: string) =>
    req<BomRow>(`/api/bom/${id}`, json("PATCH", { ...patch, reason, user: currentUser() })),
  editCallout: (id: number, text: string, reason?: string) =>
    req<CalloutRow>(`/api/callouts/${id}`, json("PATCH", { text, reason, user: currentUser() })),
  searchBom: (params: Record<string, string>) => {
    const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v));
    return req<{ total: number; items: BomRow[] }>(`/api/bom?${qs}`);
  },
  diffs: () => req<DiffRun[]>("/api/diffs"),
  diff: (id: number) => req<DiffRun>(`/api/diffs/${id}`),
  createDiff: (doc_a: number, doc_b: number) => req<DiffRun>("/api/diffs", json("POST", { doc_a, doc_b })),
  samples: () => req<Sample[]>("/api/samples"),
  loadSample: (key: string) => req<DiffRun>(`/api/samples/${key}`, { method: "POST" }),
};

export interface Sample {
  key: string;
  label: string;
  files: string[];
}

export function currentUser(): string {
  if (typeof window === "undefined") return "anonymous";
  return window.localStorage.getItem("da-user") || "anonymous";
}

export const isBusy = (status?: string) => status === "queued" || status === "processing" || status === "running";
