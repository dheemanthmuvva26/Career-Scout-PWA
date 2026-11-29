"use client";

import { useState } from "react";
import { api, Job } from "@/lib/api";

const MIN_CHARS = 400;

// Shown when a job only has a one-line description (Naukri/Indeed alert
// emails, careers-page listings). Those sites can't be fetched automatically, so the user opens the
// posting, copies the description and pastes it here once; the backend saves
// it and rescores the job against the real text.
export default function ShortJdNotice({
  job, onSaved, onForgeAnyway,
}: {
  job: Job;
  onSaved: (job: Job) => void;
  onForgeAnyway?: () => void;
}) {
  const [open, setOpen]     = useState(false);
  const [text, setText]     = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError]   = useState("");

  const len = text.trim().length;
  const openable = job.url && /^https?:/.test(job.url);

  async function save() {
    setSaving(true);
    setError("");
    try {
      onSaved(await api.setDescription(job.id, text));
      setText("");
      setOpen(false);
    } catch (e) {
      setError(e instanceof Error ? e.message.replace(/^\d+:\s*/, "") : "Could not save");
    }
    setSaving(false);
  }

  return (
    <div className="rounded-2xl p-4 mb-4"
      style={{ background: "rgba(245,158,11,0.08)", border: "1px solid rgba(245,158,11,0.35)" }}>
      <p className="text-sm font-semibold mb-1" style={{ color: "#f59e0b" }}>
        Only a one-line description
      </p>
      <p className="text-xs mb-3" style={{ color: "var(--text-2)" }}>
        It came from an alert email or a careers-page listing, so its score is a rough guess and
        a forged resume would be tailored to almost nothing. Open the posting, copy the full description and
        paste it here — the job is rescored against it.
      </p>

      {!open ? (
        <div className="flex flex-wrap gap-2">
          {openable && (
            <a href={job.url} target="_blank" rel="noopener noreferrer"
              className="px-3 py-1.5 rounded-lg text-xs font-semibold"
              style={{ background: "var(--surface-2)", color: "var(--text)", border: "1px solid var(--border)" }}>
              Open posting
            </a>
          )}
          <button onClick={() => setOpen(true)}
            className="px-3 py-1.5 rounded-lg text-xs font-semibold"
            style={{ background: "#f59e0b", color: "#111" }}>
            Paste full description
          </button>
          {onForgeAnyway && (
            <button onClick={onForgeAnyway}
              className="px-3 py-1.5 rounded-lg text-xs font-semibold"
              style={{ color: "var(--text-3)" }}>
              Forge anyway
            </button>
          )}
        </div>
      ) : (
        <>
          <textarea value={text} onChange={e => setText(e.target.value)} rows={8}
            placeholder="Paste the whole job description — responsibilities, requirements, everything."
            className="w-full rounded-xl p-3 text-xs mb-2"
            style={{ background: "var(--surface-2)", color: "var(--text)", border: "1px solid var(--border)" }} />
          <div className="flex items-center gap-2">
            <button onClick={save} disabled={saving || len < MIN_CHARS}
              className="px-3 py-1.5 rounded-lg text-xs font-semibold disabled:opacity-40"
              style={{ background: "#f59e0b", color: "#111" }}>
              {saving ? "Saving · rescoring…" : "Save & rescore"}
            </button>
            <button onClick={() => { setOpen(false); setError(""); }}
              className="px-3 py-1.5 rounded-lg text-xs font-semibold" style={{ color: "var(--text-3)" }}>
              Cancel
            </button>
            <span className="text-[11px] ml-auto mono" style={{ color: len < MIN_CHARS ? "var(--text-3)" : "#22c55e" }}>
              {len < MIN_CHARS ? `${len}/${MIN_CHARS}` : `${len} chars`}
            </span>
          </div>
          {error && <p className="text-xs mt-2" style={{ color: "#fca5a5" }}>{error}</p>}
        </>
      )}
    </div>
  );
}
