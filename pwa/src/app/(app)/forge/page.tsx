"use client";

import { useEffect, useState, Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { api, type Job, type Integrity, type AtsFlag } from "@/lib/api";
import IntegrityReport from "@/components/IntegrityReport";
import ResumeEditor from "@/components/ResumeEditor";
import ShortJdNotice from "@/components/ShortJdNotice";
import { PROFILES, PROFILE_DISPLAY, detectProfile, matchByDescription } from "@/lib/profiles";
import { useViewMode } from "@/lib/viewMode";
import SearchBar from "@/components/SearchBar";
import MissingSkillChip from "@/components/MissingSkillChip";

type AuditResult   = { score: number; missing_keywords: string[]; red_flags: string[] };
type ForgeResult   = { pdf_path?: string; ats_score?: number; profile_used?: string; error?: string; integrity?: Integrity; stored?: string; opened?: boolean };
type AtsResult     = { ats_pass?: string[]; flagged?: AtsFlag[]; overall_verdict?: string; error?: string };

type ModalState = {
  open: boolean;
  profile: string;
  display: string;
  matchedTags: string[];
  source: "auto" | "manual";
  changing: boolean;
  descText: string;
  descMatch: { profile: string; display: string } | null;
  descSearched: boolean;
};

const CLOSED_MODAL: ModalState = {
  open: false, profile: "", display: "", matchedTags: [], source: "auto",
  changing: false, descText: "", descMatch: null, descSearched: false,
};

function ForgePageInner() {
  const searchParams = useSearchParams();
  const preselectedId = searchParams.get("job");

  const [jobs, setJobs]           = useState<Job[]>([]);
  const [selected, setSelected]   = useState<Job | null>(null);
  const [profile, setProfile]     = useState("");
  const [loading, setLoading]     = useState(true);
  const [modal, setModal]         = useState<ModalState>(CLOSED_MODAL);
  const [search, setSearch]       = useState("");

  const [auditing, setAuditing]         = useState(false);
  const [auditResult, setAuditResult]   = useState<AuditResult | null>(null);

  const [forging, setForging]           = useState(false);
  const [forgeStatus, setForgeStatus]   = useState("");
  const [forgeResult, setForgeResult]   = useState<ForgeResult | null>(null);

  const [checkingAts, setCheckingAts]   = useState(false);
  const [atsResult, setAtsResult]       = useState<AtsResult | null>(null);
  const [editing, setEditing]           = useState(false);
  const [forceShortJd, setForceShortJd] = useState(false);

  const apiBase = process.env.NEXT_PUBLIC_API_URL;
  const { mode } = useViewMode();
  const isDesktop = mode === "desktop";

  useEffect(() => {
    Promise.all([
      api.jobs({ status: "new",     limit: "50" }),
      api.jobs({ status: "applied", limit: "50" }),
    ])
      .then(([n, a]) => {
        const all = [...n, ...a];
        setJobs(all);
        if (preselectedId) {
          const match = all.find(j => j.id === preselectedId);
          if (match) selectJob(match);
        }
      })
      .finally(() => setLoading(false));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function selectJob(job: Job) {
    setSelected(job);
    setAuditResult(null);
    setForgeResult(null);
    setAtsResult(null);
    setEditing(false);
    setForceShortJd(false);
    setModal(CLOSED_MODAL);
  }

  function jdSaved(job: Job) {
    setJobs(js => js.map(j => (j.id === job.id ? job : j)));
    setSelected(job);
    setAuditResult(null);
  }

  async function runAudit() {
    if (!selected) return;
    setAuditing(true);
    setAuditResult(null);
    try {
      const res = await api.auditResume(selected.short_id || selected.id);
      setAuditResult(res);
    } catch { /* silent */ }
    setAuditing(false);
  }

  function openConfirmModal() {
    if (!selected) return;
    if (!profile) {
      const { profile: det, display: disp, matchedTags } = detectProfile(selected.tags_matched ?? []);
      setModal({ ...CLOSED_MODAL, open: true, profile: det, display: disp, matchedTags, source: "auto" });
    } else {
      setModal({ ...CLOSED_MODAL, open: true, profile, display: PROFILE_DISPLAY[profile] ?? profile, matchedTags: [], source: "manual" });
    }
  }

  async function forge(profileOverride: string) {
    if (!selected) return;
    setModal(CLOSED_MODAL);
    // Persist the profile actually used so a later "Re-forge with ATS Fixes"
    // reuses it instead of falling back to a fresh (possibly different) auto-detect.
    setProfile(profileOverride);
    setForging(true);
    setForgeResult(null);
    setAtsResult(null);
    setForgeStatus("Waking up server…");
    const useProfile = profileOverride === "default" ? undefined : profileOverride || undefined;
    try {
      try { await fetch(`${apiBase}/health`, { signal: AbortSignal.timeout(25_000) }); } catch {}
      setForgeStatus("Analysing JD · tailoring bullets · fact-checking…");
      const res = await api.forge(selected.short_id || selected.id, useProfile, undefined, forceShortJd);
      setForgeResult(res);
    } catch (e: unknown) {
      const raw = e instanceof Error ? e.message : String(e);
      const msg = e instanceof Error && e.name === "AbortError" ? "Timed out — try again" : `Forge failed: ${raw}`;
      setForgeResult({ error: msg });
    }
    setForgeStatus("");
    setForging(false);
  }

  async function reforgeWithFixes() {
    if (!selected || !atsResult) return;
    setForging(true);
    setForgeResult(null);
    setAtsResult(null);
    setForgeStatus("Re-forging with ATS fixes…");
    const useProfile = profile === "default" ? undefined : profile || undefined;
    try {
      try { await fetch(`${apiBase}/health`, { signal: AbortSignal.timeout(25_000) }); } catch {}
      const hints = { flagged: (atsResult.flagged ?? []).filter(f => f.honest !== false), missing_keywords: auditResult?.missing_keywords ?? [] };
      const res = await api.forge(selected.short_id || selected.id, useProfile, hints, forceShortJd);
      setForgeResult(res);
    } catch (e: unknown) {
      setForgeResult({ error: e instanceof Error ? e.message : "Re-forge failed" });
    }
    setForgeStatus("");
    setForging(false);
  }

  async function runAtsCheck() {
    if (!selected) return;
    setCheckingAts(true);
    setAtsResult(null);
    try {
      const res = await api.atsCheck(selected.short_id || selected.id);
      setAtsResult(res);
    } catch (e: unknown) {
      setAtsResult({ error: e instanceof Error ? e.message : "ATS check failed" });
    }
    setCheckingAts(false);
  }

  function handleDescMatch() {
    const result = matchByDescription(modal.descText);
    setModal(m => ({ ...m, descMatch: result, descSearched: true }));
  }

  const scoreColor = (s: number) => s >= 75 ? "var(--green)" : s >= 55 ? "var(--amber)" : "var(--red)";

  const filteredJobs = jobs.filter((j) => {
    if (!search.trim()) return true;
    const q = search.trim().toLowerCase();
    return j.title?.toLowerCase().includes(q)
      || j.company?.toLowerCase().includes(q)
      || j.location?.toLowerCase().includes(q);
  });

  // ── Profile confirmation bottom sheet ──────────────────────────────────────
  const confirmModal = modal.open && (
    <div className="fixed inset-0 z-50 flex items-end"
      style={{ background: "rgba(0,0,0,0.55)", backdropFilter: "blur(4px)" }}
      onClick={(e) => { if (e.target === e.currentTarget) setModal(CLOSED_MODAL); }}>
      <div className="w-full max-w-lg mx-auto rounded-t-3xl p-5 pb-10 slide-up"
        style={{ background: "var(--surface)", border: "1px solid var(--border)" }}>
        <div className="w-10 h-1 rounded-full mx-auto mb-5" style={{ background: "var(--border)" }} />

        {!modal.changing ? (
          <>
            <p className="text-[10px] font-bold uppercase tracking-widest mb-3" style={{ color: "var(--text-3)" }}>
              {modal.source === "auto" ? "Auto-detected profile" : "Selected profile"}
            </p>
            <div className="flex items-center gap-3 mb-1">
              <span className="px-3 py-1.5 rounded-lg text-sm font-bold"
                style={{ background: "var(--accent-20)", color: "var(--accent)", border: "1px solid var(--accent-40)" }}>
                {modal.display}
              </span>
              {modal.source === "auto" && modal.matchedTags.length > 0 && (
                <span className="text-xs" style={{ color: "var(--text-3)" }}>
                  via: {modal.matchedTags.slice(0, 3).join(", ")}
                </span>
              )}
            </div>
            <p className="text-sm mt-3 mb-5" style={{ color: "var(--text-2)" }}>
              Does <strong style={{ color: "var(--text)" }}>{modal.display}</strong> fit this job?
            </p>
            <div className="flex gap-2">
              <button onClick={() => forge(modal.profile)}
                className="flex-1 py-3 rounded-xl text-sm font-semibold transition active:scale-95"
                style={{ background: "var(--accent)", color: "var(--on-accent)" }}>
                Yes, forge it
              </button>
              <button onClick={() => setModal(m => ({ ...m, changing: true }))}
                className="flex-1 py-3 rounded-xl text-sm font-semibold transition active:scale-95"
                style={{ background: "var(--surface-2)", color: "var(--text)", border: "1px solid var(--border)" }}>
                No, change it
              </button>
            </div>
          </>
        ) : (
          <>
            <p className="text-[10px] font-bold uppercase tracking-widest mb-3" style={{ color: "var(--text-3)" }}>
              Choose a profile
            </p>
            <div className="flex flex-wrap gap-2 mb-4">
              {PROFILES.filter(p => p.id).map(p => {
                const active = modal.profile === p.id;
                return (
                  <button key={p.id}
                    onClick={() => setModal(m => ({ ...m, profile: p.id, display: p.label, descMatch: null, descSearched: false }))}
                    className="px-3 py-1.5 rounded-lg text-xs font-semibold transition active:scale-95"
                    style={{
                      background: active ? "var(--accent-20)" : "var(--surface-2)",
                      color: active ? "var(--accent)" : "var(--text-3)",
                      border: `1px solid ${active ? "var(--accent-40)" : "var(--border)"}`,
                    }}>
                    {p.label}
                  </button>
                );
              })}
            </div>
            <p className="text-xs font-semibold mb-1.5" style={{ color: "var(--text-3)" }}>
              Or describe the role — we&apos;ll find the closest match:
            </p>
            <div className="flex gap-2 mb-3">
              <input value={modal.descText}
                onChange={e => setModal(m => ({ ...m, descText: e.target.value, descMatch: null, descSearched: false }))}
                onKeyDown={e => e.key === "Enter" && handleDescMatch()}
                placeholder="e.g. Backend engineer building REST APIs…"
                style={{ fontSize: 13 }} />
              <button onClick={handleDescMatch} disabled={!modal.descText.trim()}
                className="px-3 py-2 rounded-xl text-xs font-semibold shrink-0 disabled:opacity-40 transition active:scale-95"
                style={{ background: "var(--surface-2)", color: "var(--text)", border: "1px solid var(--border)" }}>
                Match
              </button>
            </div>
            {modal.descSearched && modal.descMatch === null && (
              <div className="rounded-xl p-3 mb-3"
                style={{ background: "rgba(239,68,68,0.06)", border: "1px solid rgba(239,68,68,0.2)" }}>
                <p className="text-xs" style={{ color: "#fca5a5" }}>
                  No matching profile found. Pick one above, or continue with Default.
                </p>
              </div>
            )}
            {modal.descMatch && (
              <div className="rounded-xl p-3 mb-3"
                style={{ background: "var(--accent-05)", border: "1px solid var(--accent-15)" }}>
                <p className="text-xs font-semibold mb-0.5" style={{ color: "var(--accent)" }}>
                  Closest match: {modal.descMatch.display}
                </p>
                <button onClick={() => setModal(m => ({ ...m, profile: m.descMatch!.profile, display: m.descMatch!.display }))}
                  className="text-xs font-semibold mt-1" style={{ color: "var(--accent)" }}>
                  Apply this profile →
                </button>
              </div>
            )}
            <div className="flex gap-2 mt-1">
              <button onClick={() => forge(modal.profile || "default")}
                className="flex-1 py-3 rounded-xl text-sm font-semibold transition active:scale-95"
                style={{ background: "var(--accent)", color: "var(--on-accent)" }}>
                Forge with {modal.display || "Default"}
              </button>
              <button onClick={() => setModal(m => ({ ...m, changing: false, descText: "", descMatch: null, descSearched: false }))}
                className="py-3 px-4 rounded-xl text-sm font-semibold transition active:scale-95"
                style={{ background: "var(--surface-2)", color: "var(--text)", border: "1px solid var(--border)" }}>
                Back
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );

  // ── Shared label style ──────────────────────────────────────────────────────
  const sectionLabel = (text: string) => (
    <p className="text-[10px] font-bold uppercase tracking-widest mb-2" style={{ color: "var(--text-3)" }}>{text}</p>
  );

  return (
    <div className="pt-6 pb-4 fade-up">
      {/* ── Desktop 2-column / Mobile single-column ── */}
      <div className={isDesktop ? "grid grid-cols-[340px_1fr] gap-8 items-start" : ""}>

        {/* ════════════════ LEFT PANEL — job browser ════════════════ */}
        <div>
          <h1 className="mb-0.5" style={{ color: "var(--text)" }}>Resume Forge</h1>
          <p className="text-sm mb-5" style={{ color: "var(--text-3)" }}>
            ATS optimisation · fact-checked · recruiter simulation
          </p>

          {sectionLabel("1 · Select a job")}
          {!loading && jobs.length > 0 && (
            <SearchBar value={search} onChange={setSearch} placeholder="Search title, company, location…" className="mb-3" />
          )}
          {loading ? (
            <div className="space-y-2 mb-4">{[1,2,3].map(i => <div key={i} className="skeleton h-14 rounded-xl"/>)}</div>
          ) : jobs.length === 0 ? (
            <div className="card p-5 text-center mb-4">
              <p className="text-sm" style={{ color: "var(--text-3)" }}>No jobs found. Scout or import first.</p>
            </div>
          ) : filteredJobs.length === 0 ? (
            <div className="card p-5 text-center mb-4">
              <p className="text-sm" style={{ color: "var(--text-3)" }}>No jobs match your search.</p>
            </div>
          ) : (
            // Mobile: capped height; Desktop: tall scrollable list
            <div className={`space-y-2 overflow-y-auto no-scrollbar mb-4 ${isDesktop ? "max-h-[55vh]" : "max-h-52"}`}>
              {filteredJobs.map(job => {
                const active = selected?.id === job.id;
                return (
                  <button key={job.id} onClick={() => selectJob(job)}
                    className="w-full text-left card card-press px-4 py-3"
                    style={{ background: active ? "var(--accent-10)" : "var(--surface)", borderColor: active ? "var(--accent-40)" : "var(--border)" }}>
                    <div className="flex items-center gap-3">
                      <div className="w-8 h-8 rounded-lg flex items-center justify-center text-xs font-bold shrink-0"
                        style={{ background: active ? "var(--accent-20)" : "var(--surface-2)", color: active ? "var(--accent)" : "var(--text-3)" }}>
                        {job.company?.charAt(0)?.toUpperCase() ?? "?"}
                      </div>
                      <div className="flex-1 min-w-0">
                        <div className="font-semibold text-sm truncate" style={{ color: "var(--text)" }}>{job.title}</div>
                        <div className="text-xs truncate" style={{ color: "var(--text-3)" }}>{job.company}{job.location ? ` · ${job.location}` : ""}</div>
                      </div>
                      {active && <svg viewBox="0 0 24 24" fill="currentColor" className="w-4 h-4 shrink-0" style={{ color: "var(--accent)" }}><path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg>}
                    </div>
                  </button>
                );
              })}
            </div>
          )}

          {/* ── Desktop-only selected job details + link ── */}
          {selected && isDesktop && (
            <div className="rounded-2xl p-4 mb-2"
              style={{ background: "var(--surface-2)", border: "1px solid var(--border)" }}>
              <p className="text-[10px] font-bold uppercase tracking-widest mb-2" style={{ color: "var(--text-3)" }}>Selected</p>
              <p className="font-semibold text-sm mb-0.5" style={{ color: "var(--text)" }}>{selected.title}</p>
              <p className="text-xs mb-3" style={{ color: "var(--text-3)" }}>
                {selected.company}{selected.location ? ` · ${selected.location}` : ""}
              </p>

              {/* Matched tags */}
              {(selected.tags_matched ?? []).length > 0 && (
                <div className="flex flex-wrap gap-1 mb-3">
                  {selected.tags_matched.slice(0, 6).map(t => (
                    <span key={t} className="text-[11px] px-2 py-0.5 rounded-full"
                      style={{ background: "rgba(34,197,94,0.08)", color: "#86efac", border: "1px solid rgba(34,197,94,0.15)" }}>
                      ✓ {t}
                    </span>
                  ))}
                </div>
              )}

              {/* Job link — most important for desktop workflow */}
              {selected.url && (
                <a href={selected.url} target="_blank" rel="noopener noreferrer"
                  className="flex items-center gap-2 text-xs font-semibold transition-opacity hover:opacity-70 w-fit"
                  style={{ color: "var(--accent)" }}>
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="w-3.5 h-3.5 shrink-0">
                    <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" strokeLinecap="round"/>
                    <polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/>
                  </svg>
                  View original listing
                </a>
              )}
            </div>
          )}
        </div>

        {/* ════════════════ RIGHT PANEL — forge controls ════════════════ */}
        <div>
          {selected?.jd_thin && !forceShortJd && (
            <ShortJdNotice job={selected} onSaved={jdSaved}
              onForgeAnyway={() => setForceShortJd(true)} />
          )}

          {/* ── Step 2: Audit ── */}
          {selected && (
            <>
              {sectionLabel("2 · Check fit before generating")}
              <button onClick={runAudit} disabled={auditing}
                className="w-full py-3 rounded-xl text-sm font-semibold transition active:scale-95 disabled:opacity-50 flex items-center justify-center gap-2 mb-3"
                style={{ background: "var(--surface-2)", color: "var(--text)", border: "1px solid var(--border)" }}>
                {auditing
                  ? <><svg className="spin w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"><path d="M12 4V2M12 22v-2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41" strokeLinecap="round"/></svg>Scoring…</>
                  : <><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="w-4 h-4"><circle cx="12" cy="12" r="10"/><path d="M12 8v4l3 3" strokeLinecap="round"/></svg>Audit My Fit</>}
              </button>

              {auditResult && auditResult.score >= 0 && (
                <div className="rounded-2xl p-4 mb-4"
                  style={{ background: "var(--surface-2)", border: "1px solid var(--border)" }}>
                  <div className="flex items-center gap-3 mb-4">
                    <div className="w-14 h-14 rounded-full flex items-center justify-center shrink-0"
                      style={{ background: `${scoreColor(auditResult.score)}18`, border: `2px solid ${scoreColor(auditResult.score)}` }}>
                      <span className="text-lg font-bold mono" style={{ color: scoreColor(auditResult.score) }}>{auditResult.score}</span>
                    </div>
                    <div>
                      <p className="font-semibold text-sm" style={{ color: "var(--text)" }}>Resume–JD Fit Score</p>
                      <p className="text-xs" style={{ color: "var(--text-3)" }}>
                        {auditResult.score >= 75 ? "Strong match — generate now" :
                         auditResult.score >= 55 ? "Decent match — forge will close gaps" :
                         "Weak match — forge will optimise keywords"}
                      </p>
                    </div>
                  </div>
                  {auditResult.missing_keywords?.length > 0 && (
                    <div className="mb-3">
                      <p className="text-[10px] font-bold uppercase tracking-widest mb-1.5" style={{ color: "var(--text-3)" }}>Top missing keywords</p>
                      <div className="flex flex-wrap gap-1.5">
                        {auditResult.missing_keywords.map(kw => (
                          <MissingSkillChip key={kw} skill={kw} className="text-xs px-2 py-0.5 rounded-full" />
                        ))}
                      </div>
                    </div>
                  )}
                  {auditResult.red_flags?.length > 0 && (
                    <div>
                      <p className="text-[10px] font-bold uppercase tracking-widest mb-1.5" style={{ color: "var(--text-3)" }}>Red flags to fix</p>
                      <ul className="space-y-1">
                        {auditResult.red_flags.map((f, i) => (
                          <li key={i} className="flex items-start gap-2 text-xs" style={{ color: "var(--text-2)" }}>
                            <span style={{ color: "#f59e0b" }}>⚠</span> {f}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}
            </>
          )}

          {/* ── Step 3: Profile ── */}
          {selected && (
            <>
              {sectionLabel("3 · Resume profile")}
              <div className="flex flex-wrap gap-2 mb-4">
                {PROFILES.map(p => {
                  const active = profile === p.id;
                  return (
                    <button key={p.id} onClick={() => setProfile(p.id)}
                      className="px-3 py-1.5 rounded-lg text-xs font-semibold transition active:scale-95"
                      style={{
                        background: active ? "var(--accent-20)" : "var(--surface-2)",
                        color: active ? "var(--accent)" : "var(--text-3)",
                        border: `1px solid ${active ? "var(--accent-40)" : "var(--border)"}`,
                      }}>
                      {p.label}
                    </button>
                  );
                })}
              </div>
            </>
          )}

          {/* ── Mobile-only: job link under controls ── */}
          {selected?.url && !isDesktop && (
            <a href={selected.url} target="_blank" rel="noopener noreferrer"
              className="mb-4 flex items-center gap-2 text-xs font-semibold"
              style={{ color: "var(--text-3)" }}>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="w-3.5 h-3.5 shrink-0">
                <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" strokeLinecap="round"/>
                <polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/>
              </svg>
              View original listing
            </a>
          )}

          {/* ── Generate button ── */}
          <button onClick={openConfirmModal} disabled={!selected || forging || (!!selected.jd_thin && !forceShortJd)}
            className="w-full py-3.5 rounded-xl text-sm font-semibold transition-all active:scale-95 disabled:opacity-40 flex items-center justify-center gap-2"
            style={{ background: "var(--accent)", color: "var(--on-accent)", boxShadow: selected ? "0 0 18px var(--accent-25)" : "none" }}>
            {forging
              ? <><svg className="spin w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"><path d="M12 4V2M12 22v-2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41" strokeLinecap="round"/></svg>Forging…</>
              : <><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="w-4 h-4"><path d="M13 10V3L4 14h7v7l9-11h-7z" strokeLinecap="round" strokeLinejoin="round"/></svg>
                Generate {profile ? PROFILES.find(p=>p.id===profile)?.label : "Auto"} Resume</>}
          </button>
          {forging && (
            <p className="text-xs text-center mt-2" style={{ color: "var(--text-3)" }}>
              {forgeStatus || "Tailoring and fact-checking bullets…"}
            </p>
          )}

          {selected?.resume_path && !forgeResult && !forging && (
            <button
              onClick={() => { setForgeResult({ pdf_path: selected.resume_path!, opened: true }); setEditing(true); }}
              className="w-full mt-2 py-2.5 rounded-xl text-xs font-semibold transition active:scale-95"
              style={{ background: "var(--surface-2)", color: "var(--text-2)", border: "1px solid var(--border)" }}>
              Open last resume · edit without re-forging
            </button>
          )}

          {/* ── Forge result ── */}
          {forgeResult && (
            <div className="mt-4">
              {forgeResult.error ? (
                <div className="card p-4 flex gap-3"
                  style={{ borderColor: "rgba(239,68,68,0.3)", background: "rgba(239,68,68,0.06)" }}>
                  <svg viewBox="0 0 24 24" fill="currentColor" className="w-5 h-5 shrink-0 mt-0.5" style={{ color: "#ef4444" }}>
                    <path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1 15h-2v-2h2v2zm0-4h-2V7h2v6z"/>
                  </svg>
                  <p className="text-sm" style={{ color: "#fca5a5" }}>{forgeResult.error}</p>
                </div>
              ) : (
                <div className="card p-5"
                  style={{ borderColor: "rgba(34,197,94,0.3)", background: "rgba(34,197,94,0.06)" }}>
                  <div className="flex items-center gap-3 mb-3">
                    <div className="w-10 h-10 rounded-full flex items-center justify-center shrink-0"
                      style={{ background: "rgba(34,197,94,0.15)" }}>
                      <svg viewBox="0 0 24 24" fill="currentColor" className="w-5 h-5" style={{ color: "#22c55e" }}>
                        <path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/>
                      </svg>
                    </div>
                    <div>
                      <p className="font-semibold text-sm" style={{ color: "#86efac" }}>{forgeResult.opened ? "Last resume" : "Resume generated!"}</p>
                      {forgeResult.profile_used && (
                        <p className="text-xs" style={{ color: "var(--text-3)" }}>Profile: {forgeResult.profile_used}</p>
                      )}
                    </div>
                    {forgeResult.ats_score !== undefined && forgeResult.ats_score >= 0 && (
                      <span className="ml-auto text-sm font-bold mono" style={{ color: "var(--accent)" }}>
                        ATS {forgeResult.ats_score}%
                      </span>
                    )}
                  </div>
                  <div className="flex gap-2">
                    {forgeResult.pdf_path && (
                      <a href={`${apiBase}/resumes/${forgeResult.pdf_path.split(/[\\/]/).pop()}`}
                        target="_blank" rel="noopener noreferrer"
                        className="flex-1 flex items-center justify-center gap-2 py-2.5 rounded-xl text-sm font-semibold transition active:scale-95"
                        style={{ background: "rgba(34,197,94,0.15)", color: "#86efac", border: "1px solid rgba(34,197,94,0.3)" }}>
                        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="w-4 h-4">
                          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" strokeLinecap="round"/>
                          <polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>
                        </svg>
                        Download PDF
                      </a>
                    )}
                    <button onClick={() => setEditing(e => !e)}
                      className="flex-1 flex items-center justify-center gap-2 py-2.5 rounded-xl text-sm font-semibold transition active:scale-95"
                      style={{ background: "var(--surface-2)", color: "var(--text)", border: "1px solid var(--border)" }}>
                      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="w-4 h-4">
                        <path d="M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z" strokeLinecap="round" strokeLinejoin="round"/>
                      </svg>
                      Edit
                    </button>
                    <button onClick={runAtsCheck} disabled={checkingAts}
                      className="flex-1 flex items-center justify-center gap-2 py-2.5 rounded-xl text-sm font-semibold transition active:scale-95 disabled:opacity-50"
                      style={{ background: "var(--accent-10)", color: "var(--accent)", border: "1px solid var(--accent-25)" }}>
                      {checkingAts
                        ? <><svg className="spin w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5"><path d="M12 4V2M12 22v-2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41" strokeLinecap="round"/></svg>Checking…</>
                        : <><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="w-4 h-4"><path d="M9 12l2 2 4-4"/><path d="M21 12c0 4.97-4.03 9-9 9s-9-4.03-9-9 4.03-9 9-9 9 4.03 9 9z" strokeLinecap="round"/></svg>ATS Check</>}
                    </button>
                  </div>
                  <IntegrityReport integrity={forgeResult.integrity} />
                  {forgeResult.stored === "local" && (
                    <p className="text-[11px] mt-2" style={{ color: "var(--text-3)" }}>
                      Saved on the server only — cloud storage is off, so this PDF won&apos;t survive the next deploy. Download it now.
                    </p>
                  )}
                </div>
              )}
              {editing && selected && !forgeResult.error && (
                <ResumeEditor
                  jobId={selected.short_id || selected.id}
                  onClose={() => setEditing(false)}
                  onRendered={(pdf) => setForgeResult(r => r ? { ...r, pdf_path: pdf } : r)}
                />
              )}
            </div>
          )}

          {/* ── ATS Check result ── */}
          {atsResult && (
            <div className="mt-3 rounded-2xl p-4"
              style={{ background: "var(--surface-2)", border: "1px solid var(--border)" }}>
              <p className="text-[10px] font-bold uppercase tracking-widest mb-3" style={{ color: "var(--text-3)" }}>
                ATS + Hiring Manager Report
              </p>
              {atsResult.error ? (
                <p className="text-sm" style={{ color: "#fca5a5" }}>{atsResult.error}</p>
              ) : (
                <>
                  {atsResult.ats_pass && atsResult.ats_pass.length > 0 && (
                    <div className="mb-3">
                      <p className="text-xs font-semibold mb-1.5" style={{ color: "var(--green)" }}>✅ ATS passes</p>
                      <div className="flex flex-wrap gap-1.5">
                        {atsResult.ats_pass.map(s => (
                          <span key={s} className="text-xs px-2 py-0.5 rounded-full"
                            style={{ background: "rgba(34,197,94,0.10)", color: "#86efac", border: "1px solid rgba(34,197,94,0.2)" }}>
                            {s}
                          </span>
                        ))}
                      </div>
                    </div>
                  )}
                  {atsResult.flagged && atsResult.flagged.length > 0 && (
                    <div className="mb-3 space-y-2">
                      <p className="text-xs font-semibold" style={{ color: "var(--amber)" }}>⚠ Flagged sections</p>
                      {atsResult.flagged.map((f, i) => f.honest === false ? (
                        <div key={i} className="rounded-xl p-3"
                          style={{ background: "var(--surface)", border: "1px dashed var(--border)" }}>
                          <p className="text-xs font-semibold mb-0.5" style={{ color: "var(--text-2)" }}>
                            {f.section} <span className="font-normal" style={{ color: "var(--text-3)" }}>· can&apos;t fix honestly</span>
                          </p>
                          <p className="text-xs mb-1" style={{ color: "var(--text-2)" }}>{f.issue}</p>
                          {f.fix && <p className="text-xs line-through" style={{ color: "var(--text-3)" }}>{f.fix}</p>}
                          {f.why_not && <p className="text-xs mt-1" style={{ color: "var(--text-3)" }}>{f.why_not}</p>}
                          {f.alternative && <p className="text-xs mt-1" style={{ color: "var(--accent)" }}>Instead: {f.alternative}</p>}
                        </div>
                      ) : (
                        <div key={i} className="rounded-xl p-3"
                          style={{ background: "rgba(245,158,11,0.06)", border: "1px solid rgba(245,158,11,0.2)" }}>
                          <p className="text-xs font-semibold mb-0.5" style={{ color: "var(--amber)" }}>{f.section}</p>
                          <p className="text-xs mb-1" style={{ color: "var(--text-2)" }}>{f.issue}</p>
                          {f.fix && <p className="text-xs italic" style={{ color: "var(--text-3)" }}>→ {f.fix}</p>}
                        </div>
                      ))}
                    </div>
                  )}
                  {atsResult.overall_verdict && (
                    <div className="rounded-xl p-3 mb-3"
                      style={{ background: "var(--accent-05)", border: "1px solid var(--accent-15)" }}>
                      <p className="text-xs font-semibold mb-0.5" style={{ color: "var(--accent)" }}>Verdict</p>
                      <p className="text-xs" style={{ color: "var(--text-2)" }}>{atsResult.overall_verdict}</p>
                    </div>
                  )}
                  {atsResult.flagged && atsResult.flagged.some(f => f.honest !== false) && (
                    <button onClick={reforgeWithFixes} disabled={forging}
                      className="w-full py-3 rounded-xl text-sm font-semibold transition-all active:scale-95 disabled:opacity-50 flex items-center justify-center gap-2"
                      style={{ background: "var(--blue-20)", color: "var(--blue-l)", border: "1px solid var(--blue-20)" }}>
                      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="w-4 h-4">
                        <path d="M23 4v6h-6M1 20v-6h6" strokeLinecap="round" strokeLinejoin="round"/>
                        <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15" strokeLinecap="round" strokeLinejoin="round"/>
                      </svg>
                      Re-forge with ATS Fixes Applied
                    </button>
                  )}
                </>
              )}
            </div>
          )}
        </div>{/* end right panel */}
      </div>{/* end grid */}

      {confirmModal}
    </div>
  );
}

export default function ForgePage() {
  return (
    <Suspense>
      <ForgePageInner />
    </Suspense>
  );
}
