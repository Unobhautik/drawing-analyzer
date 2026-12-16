"use client";

import { useState } from "react";

interface Props {
  value: string | null | undefined;
  aiValue?: string | null;
  corrected?: boolean;
  onSave: (value: string, reason: string) => Promise<unknown>;
  numeric?: boolean;
}

export default function EditableValue({ value, aiValue, corrected, onSave, numeric }: Props) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  if (!editing) {
    return (
      <span className="editable">
        <span className={corrected ? "corrected" : ""} title={corrected ? `Extracted as: ${aiValue ?? "(empty)"}` : undefined}>
          {value ?? <span className="muted">–</span>}
        </span>
        <button className="icon" title="Correct this value" onClick={(e) => {
          e.stopPropagation();
          setDraft(value ?? "");
          setReason("");
          setErr(null);
          setEditing(true);
        }}>✎</button>
      </span>
    );
  }

  const save = async () => {
    setSaving(true);
    try {
      await onSave(draft, reason);
      setEditing(false);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <span className="edit-box" onClick={(e) => e.stopPropagation()}>
      <input autoFocus value={draft} inputMode={numeric ? "numeric" : undefined}
             onChange={(e) => setDraft(e.target.value)}
             onKeyDown={(e) => {
               if (e.key === "Enter") save();
               if (e.key === "Escape") setEditing(false);
             }} />
      <input className="reason" placeholder="reason (optional)" value={reason} onChange={(e) => setReason(e.target.value)}
             onKeyDown={(e) => e.key === "Enter" && save()} />
      <button disabled={saving} onClick={save}>Save</button>
      <button className="link" onClick={() => setEditing(false)}>Cancel</button>
      {err && <span className="error">{err}</span>}
    </span>
  );
}
