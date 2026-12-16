import type { Job } from "@/lib/api";

export default function StatusBadge({ status, job }: { status: string; job?: Job | null }) {
  let text = status;
  if (job?.status === "parked") text = "waiting on AI quota";
  else if (status === "processing" && job?.progress?.sheets)
    text = `processing ${job.progress.sheets_done ?? 0}/${job.progress.sheets} sheets`;
  const tone = status === "done" ? "ok" : status === "failed" ? "bad" : status === "partial" ? "warn" : "busy";
  return (
    <span className={`badge badge-${tone}`} title={job?.last_error ?? undefined}>
      {text}
    </span>
  );
}
