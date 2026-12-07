"use client";

import { motion } from "framer-motion";
import { Scale, TrendingUp, Handshake, AlertTriangle, BookOpen } from "lucide-react";
import { cn } from "@/lib/utils";
import type { MultiRagAudit, MultiRagStress, RedressalBrief } from "@/lib/api";

interface MultiRagProps {
  audit?: MultiRagAudit | null;
  stress?: MultiRagStress | null;
  brief?: RedressalBrief | null;
}

function Card({ title, icon, children, delay = 0 }: { title: string; icon: React.ReactNode; children: React.ReactNode; delay?: number }) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 18 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ delay, duration: 0.4 }}
      className="rounded-2xl border border-white/10 bg-white/5 p-6 backdrop-blur-sm"
    >
      <div className="flex items-center gap-2 mb-4 pb-3 border-b border-white/10">
        <span className="text-slate-400">{icon}</span>
        <h3 className="text-base font-semibold tracking-wide text-white uppercase">{title}</h3>
      </div>
      {children}
    </motion.div>
  );
}

export function MultiRag({ audit, stress, brief }: MultiRagProps) {
  if (!audit && !stress && !brief) {
    return (
      <div className="rounded-2xl border border-white/10 bg-white/5 p-12 text-center">
        <p className="text-slate-400">Multi-RAG audit not available for this analysis.</p>
      </div>
    );
  }

  const clauses = audit?.clauses ?? [];
  const feats = audit?.contract_risk_features ?? {};
  const det = stress?.deterministic_math;
  const negoti = brief?.negotiation_points ?? [];

  return (
    <div className="space-y-6">
      {/* 4-domain audit summary */}
      <Card title="4-Domain Legal Audit (RBI · Consumer · Data-Protection · Bank T&Cs)" icon={<Scale className="h-4 w-4" />} delay={0}>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-5">
          <div className="rounded-xl bg-slate-900/50 p-3 text-center">
            <p className="text-xs text-slate-400 mb-1">Clauses audited</p>
            <p className="text-xl font-bold text-white">{audit?.total_clauses ?? clauses.length}</p>
          </div>
          <div className="rounded-xl bg-red-500/10 border border-red-500/20 p-3 text-center">
            <p className="text-xs text-red-400 mb-1">Predatory matches</p>
            <p className="text-xl font-bold text-red-400">{feats.predatory_clause_count ?? 0}</p>
          </div>
          <div className="rounded-xl bg-amber-500/10 border border-amber-500/20 p-3 text-center">
            <p className="text-xs text-amber-400 mb-1">Max severity</p>
            <p className="text-xl font-bold text-amber-400">{feats.max_clause_severity ?? 0}</p>
          </div>
          <div className="rounded-xl bg-slate-900/50 p-3 text-center">
            <p className="text-xs text-slate-400 mb-1">Penal stacking</p>
            <p className="text-xl font-bold text-white">{(feats.penal_stacking_flag ?? 0) === 1 ? "Yes" : "No"}</p>
          </div>
        </div>
        {clauses.length > 0 ? (
          <div className="space-y-3">
            {clauses.slice(0, 8).map((c, i) => {
              const flags = c.signals?.flags ?? [];
              const bankHits = c.hits?.bank_tnc_corpus?.length ?? 0;
              const text = (c.text ?? c.clause_text ?? "").slice(0, 220);
              return (
                <div key={i} className="rounded-xl border border-white/10 bg-white/5 p-4">
                  <p className="text-sm text-slate-300 leading-relaxed font-mono mb-2">{text}</p>
                  <div className="flex flex-wrap gap-1.5">
                    {flags.map((f) => (
                      <span key={f} className="rounded-full bg-amber-500/15 border border-amber-500/30 px-2 py-0.5 text-[10px] font-bold uppercase tracking-widest text-amber-300">
                        {f}
                      </span>
                    ))}
                    {bankHits > 0 && (
                      <span className="rounded-full bg-red-500/15 border border-red-500/30 px-2 py-0.5 text-[10px] font-bold uppercase tracking-widest text-red-300">
                        {bankHits} bank-corpus {bankHits === 1 ? "hit" : "hits"}
                      </span>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          <p className="text-sm text-slate-400">No clause-level hits — contract wording did not match predatory market patterns.</p>
        )}
      </Card>

      {/* Combined stress */}
      {stress && (
        <Card title="Combined Financial Stress (deterministic + ML)" icon={<TrendingUp className="h-4 w-4" />} delay={0.08}>
          <div className="flex items-center gap-3 mb-4">
            <span className={cn(
              "rounded-full px-3 py-1 text-xs font-bold uppercase tracking-widest border",
              (stress.combined_stress_level ?? "").toLowerCase() === "high"
                ? "bg-red-500/20 text-red-400 border-red-500/40"
                : (stress.combined_stress_level ?? "").toLowerCase() === "medium"
                ? "bg-amber-500/20 text-amber-400 border-amber-500/40"
                : "bg-green-500/20 text-green-400 border-green-500/40"
            )}>
              {stress.combined_stress_level ?? "UNKNOWN"} · {Math.round((stress.combined_stress_probability ?? 0) * 100)}%
            </span>
            {stress.risk_flag && (
              <span className="flex items-center gap-1 text-xs text-red-400"><AlertTriangle className="h-3.5 w-3.5" /> risk flag</span>
            )}
          </div>
          {det && (
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
              {[
                { label: "DTI ratio", value: det.dti_ratio?.toString() ?? "—" },
                { label: "Theoretical EMI", value: det.theoretical_emi !== undefined ? `₹${det.theoretical_emi.toLocaleString("en-IN")}` : "—" },
                { label: "Total payable", value: det.total_payable !== undefined ? `₹${det.total_payable.toLocaleString("en-IN")}` : "—" },
                { label: "Total interest", value: det.total_interest !== undefined ? `₹${det.total_interest.toLocaleString("en-IN")}` : "—" },
              ].map((s) => (
                <div key={s.label} className="rounded-xl bg-slate-900/50 p-3 text-center">
                  <p className="text-xs text-slate-400 mb-1">{s.label}</p>
                  <p className="text-sm font-bold text-white">{s.value}</p>
                </div>
              ))}
            </div>
          )}
        </Card>
      )}

      {/* Negotiation / redressal */}
      {brief && (
        <Card title="Negotiation & Redressal Brief" icon={<Handshake className="h-4 w-4" />} delay={0.16}>
          {negoti.length > 0 ? (
            <div className="space-y-3 mb-4">
              {negoti.map((n, i) => (
                <div key={i} className="grid grid-cols-1 sm:grid-cols-[1fr_2fr] gap-3 rounded-xl border border-white/10 bg-white/5 p-4">
                  <p className="text-sm font-semibold text-amber-300 leading-snug">{n.point ?? n.signal ?? `Point ${i + 1}`}</p>
                  <p className="text-sm leading-relaxed text-slate-300">{n.action ?? ""}</p>
                </div>
              ))}
            </div>
          ) : (
            <p className="text-sm text-slate-400 mb-4">No specific negotiation points.</p>
          )}
          {brief.market_deviation_note && (
            <p className="text-sm text-slate-300 leading-7 bg-white/5 rounded-xl px-4 py-3 border border-white/10 mb-3">{brief.market_deviation_note}</p>
          )}
          {brief.borrower_note && (
            <p className="text-sm text-cyan-200/90 leading-7 bg-cyan-500/5 rounded-xl px-4 py-3 border border-cyan-500/20 mb-3">{brief.borrower_note}</p>
          )}
          {(brief.escalation_path ?? []).length > 0 && (
            <div className="mt-2">
              <p className="text-xs font-semibold uppercase tracking-widest text-slate-500 mb-2">Escalation path</p>
              <ul className="space-y-2">
                {(brief.escalation_path ?? []).map((s, i) => (
                  <li key={i} className="flex items-start gap-2 text-sm text-slate-300"><BookOpen className="h-4 w-4 mt-0.5 shrink-0 text-blue-400" />{s}</li>
                ))}
              </ul>
            </div>
          )}
          {brief.citations_note && (
            <p className="mt-3 text-[11px] leading-relaxed text-slate-500 italic">{brief.citations_note}</p>
          )}
        </Card>
      )}
    </div>
  );
}
