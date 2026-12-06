import React from "react";

const STATUS_STYLE: Record<string, string> = {
  awaiting_review: "bg-amber-50 text-amber-800 border-amber-200",
  under_review: "bg-sky-50 text-sky-800 border-sky-200",
  clarification_requested: "bg-violet-50 text-violet-800 border-violet-200",
  resolution_proposed: "bg-indigo-50 text-indigo-800 border-indigo-200",
  resolved: "bg-emerald-50 text-emerald-800 border-emerald-200",
  reopened: "bg-rose-50 text-rose-800 border-rose-200",
  closed: "bg-slate-100 text-slate-700 border-slate-300",
};

const RISK_STYLE: Record<string, string> = {
  low: "bg-emerald-50 text-emerald-800 border-emerald-200",
  moderate: "bg-amber-50 text-amber-800 border-amber-200",
  high: "bg-orange-50 text-orange-800 border-orange-200",
  critical: "bg-rose-50 text-rose-800 border-rose-200",
  insufficient_evidence: "bg-slate-100 text-slate-600 border-slate-300",
};

export function StatusBadge({ value }: { value: string }) {
  const cls = STATUS_STYLE[value] || "bg-slate-100 text-slate-700 border-slate-200";
  return (
    <span
      className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium border capitalize ${cls}`}
    >
      {value.replace(/_/g, " ")}
    </span>
  );
}

export function RiskBadge({ value }: { value: string | null | undefined }) {
  const key = value || "insufficient_evidence";
  const cls = RISK_STYLE[key] || RISK_STYLE.insufficient_evidence;
  return (
    <span
      className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold border uppercase tracking-wide ${cls}`}
    >
      {key.replace(/_/g, " ")}
    </span>
  );
}
