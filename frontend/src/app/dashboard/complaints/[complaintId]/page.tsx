"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { AppShell } from "@/components/AppShell";
import { RiskBadge, StatusBadge } from "@/components/StatusBadge";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import {
  CategoryListResponse,
  CategorySummaryItem,
  ComplaintStatus,
  DepartmentItem,
  DepartmentListResponse,
  DepartmentOfficerItem,
  OfficerListResponse,
  StaffComplaintDetail,
} from "@/lib/types";

export default function ComplaintDetailWorkspacePage() {
  const params = useParams<{ complaintId: string }>();
  const complaintId = String(params.complaintId || "");
  const { session, logout, eventSeq } = useAuth();

  const [detail, setDetail] = useState<StaffComplaintDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [deptInput, setDeptInput] = useState("");
  const [officerInput, setOfficerInput] = useState("");
  const [assignReason, setAssignReason] = useState("");
  const [assignRemark, setAssignRemark] = useState("");
  const [unassignReason, setUnassignReason] = useState("");
  const [reclassCat, setReclassCat] = useState("");
  const [reclassReason, setReclassReason] = useState("");
  const [departments, setDepartments] = useState<DepartmentItem[]>([]);
  const [officers, setOfficers] = useState<DepartmentOfficerItem[]>([]);
  const [categories, setCategories] = useState<CategorySummaryItem[]>([]);
  const [statusInput, setStatusInput] = useState<ComplaintStatus>("under_review");
  const [statusReason, setStatusReason] = useState("");
  const [noteInput, setNoteInput] = useState("");
  const [clarificationInput, setClarificationInput] = useState("");
  const [resolutionInput, setResolutionInput] = useState("");
  const [resolutionEvidence, setResolutionEvidence] = useState("");
  const [escalationInput, setEscalationInput] = useState("");
  const [incidentTitle, setIncidentTitle] = useState("");
  const [incidentJurisdiction, setIncidentJurisdiction] = useState("Pune District");

  const loadDetail = useCallback(async () => {
    if (!session?.accessToken || !complaintId) return;
    setLoading(true);
    setError(null);
    try {
      const [res, deptRes, officerRes, catRes] = await Promise.all([
        apiFetch<StaffComplaintDetail>(`/staff/complaints/${complaintId}`, {
          token: session.accessToken,
          onUnauthorized: logout,
        }),
        apiFetch<DepartmentListResponse>("/departments?limit=200", {
          token: session.accessToken,
          onUnauthorized: logout,
        }).catch(() => ({ items: [], total: 0 })),
        apiFetch<OfficerListResponse>("/staff/officers", {
          token: session.accessToken,
          onUnauthorized: logout,
        }).catch(() => ({ items: [], total: 0 })),
        apiFetch<CategoryListResponse>("/categories?limit=200", {
          token: session.accessToken,
          onUnauthorized: logout,
        }).catch(() => ({ items: [], total: 0 })),
      ]);
      setDetail(res);
      setDepartments(deptRes.items);
      setOfficers(officerRes.items);
      setCategories(catRes.items);
      setDeptInput(res.assigned_department_code || "");
      setOfficerInput(res.assigned_officer_id || "");
      setReclassCat(res.category_code || "");
      setStatusInput(res.status);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load complaint details.");
    } finally {
      setLoading(false);
    }
  }, [session?.accessToken, complaintId, logout]);

  useEffect(() => {
    void loadDetail();
  }, [loadDetail, eventSeq]);

  const runAction = async (path: string, body: unknown, successMessage: string) => {
    if (!session?.accessToken || submitting) return;
    setSubmitting(true);
    setError(null);
    setFeedback(null);
    try {
      await apiFetch(path, {
        method: "POST",
        token: session.accessToken,
        body,
        onUnauthorized: logout,
      });
      setFeedback(successMessage);
      await loadDetail();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Action failed.");
    } finally {
      setSubmitting(false);
    }
  };

  const reviewRec = async (recId: string, decision: "approved" | "rejected" | "dismissed") => {
    await runAction(
      `/recommendations/${recId}/review`,
      { decision, review_notes: `Reviewed by ${session?.actorId || "staff"}` },
      `Recommendation ${decision}.`,
    );
  };

  return (
    <AppShell
      allowedRoles={["officer", "supervisor", "admin"]}
      title={`Complaint ${complaintId}`}
      subtitle="Policy checks, historical RAG, duplicate candidates, SLA intelligence, and audited officer actions."
    >
      {error && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}
      {feedback && (
        <div className="rounded-lg bg-emerald-50 border border-emerald-200 px-4 py-3 text-sm text-emerald-800">
          {feedback}
        </div>
      )}

      {loading || !detail ? (
        <div className="bg-white rounded-xl border border-slate-200 p-8 text-center text-sm text-slate-500">
          Loading complaint workspace...
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          <div className="lg:col-span-2 space-y-6">
            <section className="bg-white rounded-xl border border-slate-200 p-6 shadow-sm space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <StatusBadge value={detail.status} />
                  {detail.routing_status && (
                    <span
                      className={`text-xs px-2.5 py-0.5 rounded-full font-semibold ${
                        detail.routing_status === "pending_routing"
                          ? "bg-amber-100 text-amber-900"
                          : detail.routing_status === "awaiting_officer"
                            ? "bg-orange-100 text-orange-900"
                            : "bg-emerald-100 text-emerald-800"
                      }`}
                    >
                      Routing: {detail.routing_status.replace("_", " ")}
                    </span>
                  )}
                  <span className="text-xs px-2.5 py-0.5 rounded-full bg-slate-100 text-slate-700 capitalize">
                    {detail.originating_channel} &bull; {detail.language}
                  </span>
                  <span className="text-xs font-mono text-slate-500">
                    Reporter: {detail.masked_reporter_ref}
                  </span>
                  {detail.sentiment_label && (
                    <span
                      className={`text-xs px-2.5 py-0.5 rounded-full font-medium ${
                        detail.sentiment_label === "urgent_distressed"
                          ? "bg-rose-100 text-rose-800"
                          : detail.sentiment_label === "negative"
                            ? "bg-amber-100 text-amber-800"
                            : detail.sentiment_label === "positive"
                              ? "bg-emerald-100 text-emerald-800"
                              : "bg-slate-100 text-slate-700"
                      }`}
                      title={`Advisory sentiment (${detail.sentiment_provider ?? "ai"} — never overrides policy)`}
                    >
                      Sentiment: {detail.sentiment_label.replace("_", " ")}
                      {typeof detail.sentiment_confidence === "number"
                        ? ` (${Math.round(detail.sentiment_confidence * 100)}%)`
                        : ""}
                    </span>
                  )}
                </div>
                <span className="text-xs text-slate-500">
                  Disputes: <strong className="tabular-nums">{detail.dispute_count}</strong>
                </span>
              </div>

              <div>
                <div className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                  {detail.category_label} ({detail.category_code}) &bull; {detail.location}
                </div>
                <p className="mt-2 text-sm text-slate-900 whitespace-pre-wrap leading-relaxed">
                  {detail.description}
                </p>
              </div>

              {detail.routing_failure_reason && (
                <div className="rounded-lg bg-amber-50 border border-amber-200 p-3 text-xs text-amber-950">
                  <div className="font-semibold">Routing Advisory</div>
                  <p className="mt-1 font-mono">{detail.routing_failure_reason}</p>
                </div>
              )}

              {detail.resolution_summary && (
                <div className="rounded-lg bg-indigo-50 border border-indigo-200 p-3 text-xs text-indigo-950">
                  <div className="font-semibold">Proposed Resolution Summary</div>
                  <p className="mt-1">{detail.resolution_summary}</p>
                </div>
              )}
            </section>

            <section className="bg-white rounded-xl border border-slate-200 p-6 shadow-sm space-y-3">
              <h2 className="text-base font-bold text-slate-900">Assignment &amp; Routing History</h2>
              {!detail.assignment_history || detail.assignment_history.length === 0 ? (
                <p className="text-xs text-slate-500">No persisted assignment history entries yet.</p>
              ) : (
                <div className="space-y-2 text-xs">
                  {detail.assignment_history.map((ah) => (
                    <div
                      key={ah.assignment_id}
                      className="rounded-lg border border-slate-200 bg-slate-50 p-3 space-y-1"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold text-slate-900">
                          {ah.assignment_source.replace("_", " ")} &rarr; {ah.new_department_code || "unassigned"}{" "}
                          {ah.new_officer_id ? `/ ${ah.new_officer_id}` : ""}
                        </span>
                        <span className="text-slate-500">
                          {new Date(ah.created_at).toLocaleString()}
                        </span>
                      </div>
                      <div className="text-slate-700">{ah.reason}</div>
                      {ah.internal_remark && (
                        <div className="text-slate-500 italic">Remark: {ah.internal_remark}</div>
                      )}
                      <div className="text-[11px] font-mono text-slate-500">
                        Actor: {ah.actor_id} &bull; Routing: {ah.routing_status}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </section>

            <section className="bg-white rounded-xl border border-slate-200 p-6 shadow-sm space-y-3">
              <h2 className="text-base font-bold text-slate-900">Deterministic Policy Decision</h2>
              {detail.policy_decisions.length === 0 ? (
                <p className="text-xs text-slate-500">No policy decision persisted yet.</p>
              ) : (
                detail.policy_decisions.slice(0, 1).map((pd) => (
                  <div key={pd.decision_id} className="space-y-2 text-xs">
                    <div className="flex flex-wrap gap-2">
                      <span className="px-2 py-1 rounded bg-slate-100 font-medium">
                        Version: {pd.policy_version}
                      </span>
                      <span
                        className={`px-2 py-1 rounded font-semibold ${
                          pd.requires_human_review
                            ? "bg-amber-100 text-amber-900"
                            : "bg-emerald-100 text-emerald-900"
                        }`}
                      >
                        Human Review: {pd.requires_human_review ? "Mandatory" : "Optional"}
                      </span>
                      <span
                        className={`px-2 py-1 rounded font-semibold ${
                          pd.sensitive
                            ? "bg-rose-100 text-rose-900"
                            : "bg-slate-100 text-slate-700"
                        }`}
                      >
                        Sensitive: {pd.sensitive ? "Yes (Protected)" : "Standard"}
                      </span>
                    </div>
                    <ul className="list-disc pl-5 text-slate-600 space-y-0.5">
                      {pd.decision_reasons.map((r, i) => (
                        <li key={i}>{r}</li>
                      ))}
                    </ul>
                  </div>
                ))
              )}
            </section>

            <section className="grid grid-cols-1 md:grid-cols-2 gap-6">
              <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-2">
                <h3 className="text-sm font-bold text-slate-900">SLA Risk Prediction</h3>
                {detail.sla_prediction ? (
                  <div className="space-y-2 text-xs">
                    <div className="flex items-center justify-between">
                      <RiskBadge value={detail.sla_prediction.risk_level} />
                      {detail.sla_prediction.is_experimental && (
                        <span className="text-[10px] px-2 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200">
                          Experimental Synthetic Model
                        </span>
                      )}
                    </div>
                    {detail.sla_prediction.prediction_status === "completed" ? (
                      <div className="grid grid-cols-2 gap-2 pt-1 tabular-nums">
                        <div>
                          <span className="text-slate-500">Est. Resolution:</span>{" "}
                          <strong>{detail.sla_prediction.predicted_resolution_days?.toFixed(1)}d</strong>
                        </div>
                        <div>
                          <span className="text-slate-500">Breach Prob:</span>{" "}
                          <strong>
                            {Math.round((detail.sla_prediction.sla_breach_probability || 0) * 100)}%
                          </strong>
                        </div>
                      </div>
                    ) : (
                      <p className="text-slate-600">
                        {detail.sla_prediction.insufficient_data_reason ||
                          "Prediction unavailable."}
                      </p>
                    )}
                    <ul className="list-disc pl-4 text-slate-600 space-y-0.5">
                      {detail.sla_prediction.contributing_factors.map((f, idx) => (
                        <li key={idx}>{f}</li>
                      ))}
                    </ul>
                  </div>
                ) : (
                  <p className="text-xs text-slate-500">No prediction loaded.</p>
                )}
              </div>

              <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-2">
                <h3 className="text-sm font-bold text-slate-900">
                  Duplicate &amp; Incident Intelligence
                </h3>
                {detail.incidents.length > 0 && (
                  <div className="text-xs bg-indigo-50 border border-indigo-200 rounded p-2">
                    Linked Incident: <strong>{detail.incidents[0].incident_reference}</strong> (
                    {detail.incidents[0].complaint_count} linked)
                  </div>
                )}
                {detail.related_candidates && detail.related_candidates.candidates.length > 0 ? (
                  <ul className="space-y-1.5 text-xs">
                    {detail.related_candidates.candidates.slice(0, 4).map((cand) => (
                      <li key={cand.id} className="p-2 rounded bg-slate-50 border border-slate-100">
                        <div className="font-mono font-semibold text-slate-800">
                          {cand.candidate_complaint_id} ({Math.round(cand.candidate_score * 100)}%)
                        </div>
                        <div className="text-slate-600">{cand.explanation}</div>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-xs text-slate-500">No duplicate candidates flagged.</p>
                )}
                <div className="pt-2 border-t border-slate-100 space-y-2">
                  <input
                    type="text"
                    placeholder="New incident title..."
                    value={incidentTitle}
                    onChange={(e) => setIncidentTitle(e.target.value)}
                    className="w-full rounded border border-slate-300 px-2.5 py-1.5 text-xs"
                  />
                  <div className="flex gap-2">
                    <input
                      type="text"
                      value={incidentJurisdiction}
                      onChange={(e) => setIncidentJurisdiction(e.target.value)}
                      className="flex-1 rounded border border-slate-300 px-2.5 py-1.5 text-xs"
                    />
                    <button
                      type="button"
                      disabled={submitting}
                      onClick={() =>
                        void runAction(
                          "/incidents",
                          {
                            title: incidentTitle || `${detail.category_label} cluster`,
                            category_code: detail.category_code,
                            jurisdiction: incidentJurisdiction,
                            locality: detail.location,
                            initial_complaint_id: detail.complaint_id,
                            linking_reason: "Officer grouped incident from detail console.",
                          },
                          "Created incident cluster and linked complaint.",
                        )
                      }
                      className="px-3 py-1.5 rounded bg-indigo-700 text-white text-xs font-semibold cursor-pointer disabled:opacity-60"
                    >
                      Group Incident
                    </button>
                  </div>
                </div>
              </div>
            </section>

            {detail.historical_evidence && (
              <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-2">
                <h3 className="text-sm font-bold text-slate-900">
                  Historical Evidence Retrieval (pgvector RAG)
                </h3>
                <p className="text-xs text-slate-700">
                  {detail.historical_evidence.evidence_summary.narrative_summary}
                </p>
                {detail.historical_evidence.results.slice(0, 3).map((hit) => (
                  <div
                    key={hit.historical_case_id}
                    className="text-xs p-2.5 rounded bg-slate-50 border border-slate-100"
                  >
                    <div className="font-semibold text-slate-800">
                      {hit.historical_case_id} &bull; {hit.resolution_status} &bull; Score{" "}
                      {Math.round((hit.combined_score ?? hit.similarity_score ?? 0) * 100)}%
                    </div>
                    <div className="text-slate-600 mt-0.5">
                      {hit.sanitized_excerpt || hit.summary}
                    </div>
                  </div>
                ))}
              </section>
            )}

            <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-3">
              <h3 className="text-sm font-bold text-slate-900">Communications &amp; Audit Trail</h3>
              <div className="space-y-2 text-xs">
                {detail.communications.map((c) => (
                  <div key={c.id} className="p-2.5 rounded-lg border border-slate-200 bg-slate-50">
                    <div className="flex justify-between font-semibold text-slate-800">
                      <span className="capitalize">
                        {c.entry_type.replace(/_/g, " ")} ({c.visibility})
                      </span>
                      <span className="text-slate-500">
                        {c.author_actor_id} &bull; {new Date(c.created_at).toLocaleString()}
                      </span>
                    </div>
                    <p className="mt-1 text-slate-700">{c.body}</p>
                  </div>
                ))}
              </div>

              <div className="pt-3 border-t border-slate-200 space-y-1.5 text-xs max-h-64 overflow-y-auto">
                {detail.audit_entries.map((a) => (
                  <div key={a.audit_id} className="flex items-start justify-between gap-3 py-1">
                    <div>
                      <span className="font-mono font-semibold text-slate-900">{a.action}</span>
                      <span className="text-slate-500">
                        {" "}
                        by {a.actor_type.toUpperCase()} ({a.actor_id})
                      </span>
                      {a.reason && <div className="text-slate-600">{a.reason}</div>}
                    </div>
                    <span className="text-slate-400 shrink-0">
                      {new Date(a.timestamp).toLocaleTimeString()}
                    </span>
                  </div>
                ))}
              </div>
            </section>
          </div>

          <aside className="space-y-4">
            <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm space-y-2 text-xs">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-bold text-slate-900">Quick Investigation Actions</h3>
                <Link
                  href="/dashboard/observatory"
                  className="text-sky-700 font-semibold hover:underline"
                >
                  AI Observatory &rarr;
                </Link>
              </div>
              {(detail.status === "awaiting_review" || detail.status === "reopened") && (
                <button
                  type="button"
                  disabled={submitting}
                  onClick={() =>
                    void runAction(
                      `/complaints/${complaintId}/status`,
                      {
                        status: "under_review",
                        reason: "Officer accepted assignment and began investigation.",
                      },
                      "Investigation started (status moved to under_review).",
                    )
                  }
                  className="w-full rounded-lg bg-indigo-700 text-white py-2 font-semibold cursor-pointer disabled:opacity-60"
                >
                  Accept &amp; Begin Investigation
                </button>
              )}
            </div>

            {detail.recommendations.length > 0 && (
              <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm space-y-2">
                <h3 className="text-sm font-bold text-slate-900">AI Recommendations</h3>
                {detail.recommendations.map((rec) => (
                  <div key={rec.recommendation_id} className="p-2.5 rounded border border-slate-200 text-xs space-y-2">
                    <div className="font-semibold text-slate-900">{rec.title}</div>
                    <p className="text-slate-600">{rec.reason}</p>
                    <div className="text-[11px] text-slate-500 capitalize">Status: {rec.status}</div>
                    {rec.status === "pending_review" && (
                      <div className="flex gap-2">
                        <button
                          type="button"
                          disabled={submitting}
                          onClick={() => void reviewRec(rec.recommendation_id, "approved")}
                          className="px-2.5 py-1 rounded bg-emerald-700 text-white font-medium cursor-pointer disabled:opacity-60"
                        >
                          Approve
                        </button>
                        <button
                          type="button"
                          disabled={submitting}
                          onClick={() => void reviewRec(rec.recommendation_id, "dismissed")}
                          className="px-2.5 py-1 rounded bg-slate-200 text-slate-800 font-medium cursor-pointer disabled:opacity-60"
                        >
                          Dismiss
                        </button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}

            <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm space-y-3 text-xs">
              <h3 className="text-sm font-bold text-slate-900">Assign Department &amp; Officer</h3>
              {departments.length > 0 ? (
                <select
                  value={deptInput}
                  onChange={(e) => {
                    setDeptInput(e.target.value);
                    setOfficerInput("");
                  }}
                  className="w-full rounded border border-slate-300 px-2.5 py-1.5 bg-white"
                >
                  <option value="">Select department...</option>
                  {departments.map((d) => (
                    <option key={d.department_code} value={d.department_code}>
                      {d.department_name} ({d.department_code})
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  type="text"
                  value={deptInput}
                  onChange={(e) => setDeptInput(e.target.value)}
                  placeholder="Department code (e.g. synth_hostel_dining)"
                  className="w-full rounded border border-slate-300 px-2.5 py-1.5"
                />
              )}

              {officers.length > 0 ? (
                <select
                  value={officerInput}
                  onChange={(e) => setOfficerInput(e.target.value)}
                  className="w-full rounded border border-slate-300 px-2.5 py-1.5 bg-white"
                >
                  <option value="">-- Leave Awaiting Officer Selection --</option>
                  {officers
                    .filter(
                      (off) =>
                        !deptInput ||
                        off.department_code.toLowerCase() === deptInput.trim().toLowerCase(),
                    )
                    .map((off) => (
                      <option
                        key={off.officer_id}
                        value={off.officer_id}
                        disabled={!off.is_active || !off.is_available}
                      >
                        {off.display_name} ({off.officer_id})
                        {!off.is_available ? " [Unavailable]" : ""}
                      </option>
                    ))}
                </select>
              ) : (
                <input
                  type="text"
                  value={officerInput}
                  onChange={(e) => setOfficerInput(e.target.value)}
                  placeholder="Officer ID (optional)"
                  className="w-full rounded border border-slate-300 px-2.5 py-1.5"
                />
              )}

              <input
                type="text"
                value={assignReason}
                onChange={(e) => setAssignReason(e.target.value)}
                placeholder="Assignment justification..."
                className="w-full rounded border border-slate-300 px-2.5 py-1.5"
              />
              <input
                type="text"
                value={assignRemark}
                onChange={(e) => setAssignRemark(e.target.value)}
                placeholder="Internal staff remark (optional)"
                className="w-full rounded border border-slate-300 px-2.5 py-1.5"
              />
              <button
                type="button"
                disabled={submitting || !deptInput.trim()}
                onClick={() =>
                  void runAction(
                    `/complaints/${complaintId}/assign`,
                    {
                      department_code: deptInput.trim(),
                      officer_id: officerInput || null,
                      reason: assignReason.trim() || "Assigned by authorized staff.",
                      internal_remark: assignRemark.trim() || null,
                      expected_version: detail.version ?? undefined,
                    },
                    "Complaint assigned cleanly.",
                  )
                }
                className="w-full rounded-lg bg-sky-700 text-white py-2 font-semibold cursor-pointer disabled:opacity-60"
              >
                Assign Grievance
              </button>

              {(session?.role === "supervisor" || session?.role === "admin") &&
                detail.assigned_officer_id && (
                  <div className="pt-2 border-t border-slate-100 space-y-2">
                    <input
                      type="text"
                      value={unassignReason}
                      onChange={(e) => setUnassignReason(e.target.value)}
                      placeholder="Reason to unassign officer..."
                      className="w-full rounded border border-slate-300 px-2.5 py-1.5"
                    />
                    <button
                      type="button"
                      disabled={submitting || unassignReason.trim().length < 3}
                      onClick={() =>
                        void runAction(
                          `/complaints/${complaintId}/unassign-officer`,
                          {
                            reason: unassignReason.trim(),
                            expected_version: detail.version ?? undefined,
                          },
                          "Officer unassigned cleanly; returned to department queue.",
                        )
                      }
                      className="w-full rounded-lg border border-amber-300 bg-amber-50 text-amber-900 py-1.5 font-semibold cursor-pointer disabled:opacity-60"
                    >
                      Unassign Officer
                    </button>
                  </div>
                )}

              {(session?.role === "supervisor" || session?.role === "admin") && (
                <div className="pt-2 border-t border-slate-100 space-y-2">
                  <div className="font-semibold text-slate-800">Reclassify Category</div>
                  {categories.length > 0 ? (
                    <select
                      value={reclassCat}
                      onChange={(e) => setReclassCat(e.target.value)}
                      className="w-full rounded border border-slate-300 px-2.5 py-1.5 bg-white"
                    >
                      <option value="">Select target category...</option>
                      {Array.from(
                        new Map(categories.map((c) => [c.category_code, c])).values(),
                      ).map((cat) => (
                        <option key={cat.category_code} value={cat.category_code}>
                          {cat.category_name} ({cat.category_code})
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input
                      type="text"
                      value={reclassCat}
                      onChange={(e) => setReclassCat(e.target.value)}
                      placeholder="Category code"
                      className="w-full rounded border border-slate-300 px-2.5 py-1.5"
                    />
                  )}
                  <input
                    type="text"
                    value={reclassReason}
                    onChange={(e) => setReclassReason(e.target.value)}
                    placeholder="Reclassification reason..."
                    className="w-full rounded border border-slate-300 px-2.5 py-1.5"
                  />
                  <button
                    type="button"
                    disabled={submitting || !reclassCat.trim() || reclassReason.trim().length < 3}
                    onClick={() =>
                      void runAction(
                        `/complaints/${complaintId}/reclassify`,
                        {
                          category_code: reclassCat.trim(),
                          reason: reclassReason.trim(),
                          expected_version: detail.version ?? undefined,
                        },
                        "Category reclassified and routing recalculated.",
                      )
                    }
                    className="w-full rounded-lg border border-indigo-300 bg-indigo-50 text-indigo-900 py-1.5 font-semibold cursor-pointer disabled:opacity-60"
                  >
                    Reclassify &amp; Re-Route
                  </button>
                </div>
              )}
            </div>

            <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm space-y-3 text-xs">
              <h3 className="text-sm font-bold text-slate-900">Request Citizen Clarification</h3>
              <textarea
                rows={2}
                value={clarificationInput}
                onChange={(e) => setClarificationInput(e.target.value)}
                placeholder="Ask the citizen for specific missing details..."
                className="w-full rounded border border-slate-300 p-2"
              />
              <button
                type="button"
                disabled={submitting}
                onClick={() =>
                  void runAction(
                    `/complaints/${complaintId}/request-clarification`,
                    { question: clarificationInput },
                    "Clarification request sent to citizen.",
                  )
                }
                className="w-full rounded-lg bg-violet-700 text-white py-2 font-semibold cursor-pointer disabled:opacity-60"
              >
                Send Clarification Request
              </button>
            </div>

            <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm space-y-3 text-xs">
              <h3 className="text-sm font-bold text-slate-900">Propose Resolution</h3>
              <textarea
                rows={2}
                value={resolutionInput}
                onChange={(e) => setResolutionInput(e.target.value)}
                placeholder="Document corrective action taken..."
                className="w-full rounded border border-slate-300 p-2"
              />
              <input
                type="text"
                value={resolutionEvidence}
                onChange={(e) => setResolutionEvidence(e.target.value)}
                placeholder="Evidence / work-order reference (optional)"
                className="w-full rounded border border-slate-300 px-2.5 py-1.5"
              />
              <button
                type="button"
                disabled={submitting}
                onClick={() => {
                  const summary = resolutionEvidence.trim()
                    ? `${resolutionInput.trim()}\nEvidence Ref: ${resolutionEvidence.trim()}`
                    : resolutionInput.trim();
                  void runAction(
                    `/complaints/${complaintId}/propose-resolution`,
                    { resolution_summary: summary },
                    "Resolution proposed; citizen notified to confirm or dispute.",
                  );
                }}
                className="w-full rounded-lg bg-emerald-700 text-white py-2 font-semibold cursor-pointer disabled:opacity-60"
              >
                Propose Resolution
              </button>
            </div>

            <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm space-y-3 text-xs">
              <h3 className="text-sm font-bold text-slate-900">Status &amp; Internal Note</h3>
              <select
                value={statusInput}
                onChange={(e) => setStatusInput(e.target.value as ComplaintStatus)}
                className="w-full rounded border border-slate-300 px-2.5 py-1.5 bg-white"
              >
                <option value="under_review">Under Review</option>
                <option value="resolved">Resolved (Supervisor Sign-off for Sensitive)</option>
                <option value="reopened">Reopened</option>
                <option value="closed">Closed</option>
              </select>
              <input
                type="text"
                value={statusReason}
                onChange={(e) => setStatusReason(e.target.value)}
                placeholder="Reason for status update..."
                className="w-full rounded border border-slate-300 px-2.5 py-1.5"
              />
              <button
                type="button"
                disabled={submitting}
                onClick={() =>
                  void runAction(
                    `/complaints/${complaintId}/status`,
                    { status: statusInput, reason: statusReason || "Officer updated status." },
                    "Complaint status updated.",
                  )
                }
                className="w-full rounded-lg bg-slate-800 text-white py-2 font-semibold cursor-pointer disabled:opacity-60"
              >
                Update Status
              </button>

              <div className="pt-2 border-t border-slate-100 space-y-2">
                <textarea
                  rows={2}
                  value={noteInput}
                  onChange={(e) => setNoteInput(e.target.value)}
                  placeholder="Staff-only internal note (hidden from citizen)..."
                  className="w-full rounded border border-slate-300 p-2"
                />
                <button
                  type="button"
                  disabled={submitting}
                  onClick={() =>
                    void runAction(
                      `/complaints/${complaintId}/notes`,
                      { body: noteInput },
                      "Staff internal note saved.",
                    )
                  }
                  className="w-full rounded-lg border border-slate-300 bg-slate-50 py-1.5 font-semibold text-slate-800 cursor-pointer disabled:opacity-60"
                >
                  Save Internal Note
                </button>
              </div>
            </div>

            <div className="bg-white rounded-xl border border-rose-200 p-4 shadow-sm space-y-2 text-xs">
              <h3 className="text-sm font-bold text-rose-900">Escalate to Supervisor</h3>
              <input
                type="text"
                value={escalationInput}
                onChange={(e) => setEscalationInput(e.target.value)}
                placeholder="Escalation justification..."
                className="w-full rounded border border-rose-200 px-2.5 py-1.5"
              />
              <button
                type="button"
                disabled={submitting}
                onClick={() =>
                  void runAction(
                    `/complaints/${complaintId}/escalate`,
                    { reason: escalationInput },
                    "Complaint escalated to supervisor queue.",
                  )
                }
                className="w-full rounded-lg bg-rose-700 text-white py-2 font-semibold cursor-pointer disabled:opacity-60"
              >
                Escalate Case
              </button>
            </div>
          </aside>
        </div>
      )}
    </AppShell>
  );
}
