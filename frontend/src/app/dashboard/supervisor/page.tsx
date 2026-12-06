"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { AppShell } from "@/components/AppShell";
import { RiskBadge, StatusBadge } from "@/components/StatusBadge";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import {
  DepartmentAnalyticsItem,
  ModelDriftReport,
  OperationalStatus,
  ProactiveRecommendation,
  StaffComplaintListItem,
  TrendItem,
} from "@/lib/types";

export default function SupervisorCommandPage() {
  const { session, logout, eventSeq } = useAuth();
  const [departments, setDepartments] = useState<DepartmentAnalyticsItem[]>([]);
  const [trends, setTrends] = useState<TrendItem[]>([]);
  const [recs, setRecs] = useState<ProactiveRecommendation[]>([]);
  const [queueItems, setQueueItems] = useState<StaffComplaintListItem[]>([]);
  const [assignInputs, setAssignInputs] = useState<Record<string, { dept: string; officer: string }>>({});
  const [drift, setDrift] = useState<ModelDriftReport | null>(null);
  const [ops, setOps] = useState<OperationalStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadSupervisorData = useCallback(async () => {
    if (!session?.accessToken) return;
    setLoading(true);
    setError(null);
    try {
      const [deptRes, trendRes, recRes, driftRes, opsRes, queueRes] = await Promise.all([
        apiFetch<{ departments: DepartmentAnalyticsItem[] }>("/analytics/departments", {
          token: session.accessToken,
          onUnauthorized: logout,
        }),
        apiFetch<{ trends: TrendItem[] }>("/analytics/trends", {
          token: session.accessToken,
          onUnauthorized: logout,
        }),
        apiFetch<{ items: ProactiveRecommendation[] }>("/recommendations?limit=30", {
          token: session.accessToken,
          onUnauthorized: logout,
        }),
        apiFetch<ModelDriftReport>("/analytics/drift", {
          token: session.accessToken,
          onUnauthorized: logout,
        }),
        apiFetch<OperationalStatus>("/ops/status", {
          token: session.accessToken,
          onUnauthorized: logout,
        }),
        apiFetch<{ items: StaffComplaintListItem[] }>("/staff/complaints?limit=15", {
          token: session.accessToken,
          onUnauthorized: logout,
        }),
      ]);
      setDepartments(deptRes.departments);
      setTrends(trendRes.trends);
      setRecs(recRes.items);
      setDrift(driftRes);
      setOps(opsRes);
      setQueueItems(queueRes.items);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load supervisor analytics.");
    } finally {
      setLoading(false);
    }
  }, [session?.accessToken, logout]);

  useEffect(() => {
    void loadSupervisorData();
  }, [loadSupervisorData, eventSeq]);

  const handleRecDecision = async (recId: string, decision: "approved" | "rejected" | "dismissed") => {
    if (!session?.accessToken || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      await apiFetch(`/recommendations/${recId}/review`, {
        method: "POST",
        token: session.accessToken,
        body: { decision, review_notes: `Supervisor authorization (${session.actorId}).` },
        onUnauthorized: logout,
      });
      await loadSupervisorData();
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Failed to record recommendation decision.",
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AppShell
      allowedRoles={["supervisor", "admin"]}
      title="Supervisor & Operations Command"
      subtitle="Department workload intelligence, human-authorized escalations, PSI model drift, and system health."
    >
      {error && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}

      <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-bold text-slate-900">Department Workload &amp; SLA Performance</h2>
          <span className="text-xs text-slate-500">
            Low-sample departments are marked ineligible to prevent unfair rankings.
          </span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-200 text-slate-500 uppercase">
              <tr>
                <th className="py-2 pr-3">Department</th>
                <th className="py-2 pr-3">Sample Size</th>
                <th className="py-2 pr-3">Open / Overdue</th>
                <th className="py-2 pr-3">Median Resolution</th>
                <th className="py-2 pr-3">Breach Rate</th>
                <th className="py-2 pr-3">Workload Risk</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {departments.map((d) => (
                <tr key={d.department_code}>
                  <td className="py-2.5 pr-3 font-semibold text-slate-900">
                    {d.department_name || d.department_code}
                    {!d.ranking_eligible && (
                      <div className="text-[10px] font-normal text-amber-700">
                        {d.sample_sufficiency_note || "Insufficient samples for ranking"}
                      </div>
                    )}
                  </td>
                  <td className="py-2.5 pr-3 tabular-nums">
                    {d.historical_total_cases} ({d.historical_resolved_sample_size} resolved)
                  </td>
                  <td className="py-2.5 pr-3 tabular-nums">
                    {d.open_complaints} open / <strong className="text-rose-700">{d.overdue_complaints}</strong> overdue
                  </td>
                  <td className="py-2.5 pr-3 tabular-nums">
                    {d.median_resolution_days !== null ? `${d.median_resolution_days.toFixed(1)}d` : "N/A"}
                  </td>
                  <td className="py-2.5 pr-3 tabular-nums">
                    {d.sla_breach_rate !== null ? `${Math.round(d.sla_breach_rate * 100)}%` : "N/A"}
                  </td>
                  <td className="py-2.5 pr-3">
                    <RiskBadge value={d.predicted_workload_risk} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-bold text-slate-900">Escalations &amp; Recommendation Queue</h2>
            <button
              type="button"
              disabled={submitting}
              onClick={async () => {
                if (!session?.accessToken || submitting) return;
                setSubmitting(true);
                setError(null);
                try {
                  await apiFetch("/recommendations/refresh", {
                    method: "POST",
                    token: session.accessToken,
                    onUnauthorized: logout,
                  });
                  await loadSupervisorData();
                } catch (err) {
                  setError(
                    err instanceof ApiError
                      ? err.message
                      : "Failed to re-evaluate recommendation rules.",
                  );
                } finally {
                  setSubmitting(false);
                }
              }}
              className="text-xs px-2.5 py-1 rounded border border-slate-300 bg-slate-50 font-medium cursor-pointer disabled:opacity-50"
            >
              Re-evaluate Rules
            </button>
          </div>
          {recs.length === 0 ? (
            <p className="text-xs text-slate-500">No escalation recommendations queued.</p>
          ) : (
            <div className="space-y-2.5 text-xs">
              {recs.map((rec) => (
                <div key={rec.recommendation_id} className="p-3 rounded-lg border border-slate-200 space-y-1.5">
                  <div className="flex justify-between gap-2">
                    <span className="font-semibold text-slate-900">{rec.title}</span>
                    <RiskBadge value={rec.risk_level} />
                  </div>
                  <p className="text-slate-600">{rec.reason}</p>
                  <div className="flex items-center justify-between pt-1">
                    <span className="capitalize text-slate-500">Status: {rec.status}</span>
                    {rec.status === "pending_review" && (
                      <div className="flex gap-2">
                        <button
                          type="button"
                          disabled={submitting}
                          onClick={() => void handleRecDecision(rec.recommendation_id, "approved")}
                          className="px-2.5 py-1 rounded bg-emerald-700 text-white font-semibold cursor-pointer disabled:opacity-50"
                        >
                          Authorize
                        </button>
                        <button
                          type="button"
                          disabled={submitting}
                          onClick={() => void handleRecDecision(rec.recommendation_id, "rejected")}
                          className="px-2.5 py-1 rounded bg-rose-700 text-white font-semibold cursor-pointer disabled:opacity-50"
                        >
                          Reject
                        </button>
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="space-y-6">
          <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-3">
            <h2 className="text-sm font-bold text-slate-900">Operational Telemetry &amp; Drift</h2>
            {ops && (
              <div className="grid grid-cols-2 gap-2 text-xs">
                <div className="p-2.5 rounded bg-slate-50 border border-slate-100">
                  <div className="text-slate-500">PostgreSQL</div>
                  <div className="font-bold text-slate-900 capitalize">
                    {ops.database_status} ({ops.database_backend})
                  </div>
                </div>
                <div className="p-2.5 rounded bg-slate-50 border border-slate-100">
                  <div className="text-slate-500">WhatsApp / Telegram</div>
                  <div className="font-bold text-slate-900">
                    WA: {ops.whatsapp_provider} / TG: {ops.telegram_configured ? "Ready" : "Optional"}
                  </div>
                </div>
                <div className="p-2.5 rounded bg-slate-50 border border-slate-100">
                  <div className="text-slate-500">Failed Webhooks / Notifs</div>
                  <div className="font-bold tabular-nums text-slate-900">
                    {ops.failed_webhooks_persisted} webhooks / {ops.failed_notifications_persisted} notifs
                  </div>
                </div>
                <div className="p-2.5 rounded bg-slate-50 border border-slate-100">
                  <div className="text-slate-500">Langfuse &amp; Worker</div>
                  <div className="font-bold text-slate-900">
                    LF: {ops.langfuse_enabled ? "On" : "Local"} / Worker: {ops.telemetry.worker_status}
                    {typeof ops.telemetry.worker_iterations === "number"
                      ? ` (#${ops.telemetry.worker_iterations})`
                      : ""}
                  </div>
                </div>
              </div>
            )}
            {ops && ops.telemetry.recent_failures && ops.telemetry.recent_failures.length > 0 && (
              <div className="text-[11px] text-rose-700 bg-rose-50 border border-rose-200 rounded p-2">
                Recent failures: {ops.telemetry.recent_failures.length} recorded (latest:{" "}
                {ops.telemetry.recent_failures[ops.telemetry.recent_failures.length - 1]?.error_code || "unknown"})
              </div>
            )}
            {loading && !ops && (
              <div className="text-xs text-slate-500">Loading operational telemetry...</div>
            )}
            {drift && (
              <div className="p-3 rounded bg-slate-50 border border-slate-200 text-xs space-y-2">
                <div className="font-semibold">
                  Feature Drift ({drift.model_version}): {drift.overall_status} ({drift.sample_count}/
                  {drift.minimum_required_samples} samples)
                </div>
                <p className="text-slate-600">{drift.note}</p>
                {drift.feature_reports.length > 0 && (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 pt-1">
                    {drift.feature_reports.map((fr) => (
                      <div
                        key={fr.feature_name}
                        className="px-2 py-1 rounded bg-white border border-slate-200 flex justify-between gap-2"
                      >
                        <span className="font-mono text-[11px] text-slate-700 truncate">
                          {fr.feature_name}
                        </span>
                        <span className="font-semibold tabular-nums">
                          {fr.psi !== null ? `PSI ${fr.psi.toFixed(3)}` : fr.status}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>

          <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-2">
            <h2 className="text-sm font-bold text-slate-900">Locality &amp; Category Trends</h2>
            {trends.length === 0 ? (
              <p className="text-xs text-slate-500">Insufficient recent trend samples.</p>
            ) : (
              <ul className="space-y-2 text-xs">
                {trends.slice(0, 5).map((t, idx) => (
                  <li key={idx} className="p-2 rounded bg-slate-50 border border-slate-100">
                    <div className="font-semibold text-slate-900">
                      {t.subject_key} ({t.trend_type})
                    </div>
                    <div className="text-slate-600">{t.summary}</div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </section>

        <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-3">
          <div className="flex items-center justify-between gap-3">
            <div>
              <h2 className="text-sm font-bold text-slate-900">
                Department Queue &amp; Reassignment Control
              </h2>
              <p className="text-xs text-slate-500">
                Assign unassigned complaints or reassign cases across officers within your authorized scope.
              </p>
            </div>
            <Link
              href="/dashboard/complaints"
              className="text-xs font-semibold text-sky-700 hover:underline"
            >
              Open Full Queue &rarr;
            </Link>
          </div>
          {queueItems.length === 0 ? (
            <p className="text-xs text-slate-500">No complaints currently in queue.</p>
          ) : (
            <div className="space-y-2">
              {queueItems.slice(0, 8).map((item) => {
                const draft = assignInputs[item.complaint_id] || {
                  dept: item.assigned_department_code || "",
                  officer: item.assigned_officer_id || "",
                };
                return (
                  <div
                    key={item.complaint_id}
                    className="p-3 rounded-lg border border-slate-200 bg-slate-50 flex flex-col lg:flex-row lg:items-center justify-between gap-3 text-xs"
                  >
                    <div className="space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <Link
                          href={`/dashboard/complaints/${item.complaint_id}`}
                          className="font-mono font-bold text-sky-700 hover:underline"
                        >
                          {item.complaint_id}
                        </Link>
                        <StatusBadge value={item.status} />
                        {item.sla_risk_level && <RiskBadge value={item.sla_risk_level} />}
                        {item.requires_human_review && (
                          <span className="px-2 py-0.5 rounded bg-violet-100 text-violet-800 font-semibold">
                            Human Review
                          </span>
                        )}
                      </div>
                      <div className="text-slate-600">
                        Category: {item.category_code} &bull; Dept:{" "}
                        {item.assigned_department_code || "Unassigned"} &bull; Officer:{" "}
                        {item.assigned_officer_id || "Unassigned"}
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <input
                        type="text"
                        value={draft.dept}
                        onChange={(e) =>
                          setAssignInputs((prev) => ({
                            ...prev,
                            [item.complaint_id]: { ...draft, dept: e.target.value },
                          }))
                        }
                        placeholder="Dept code"
                        className="w-28 rounded border border-slate-300 bg-white px-2 py-1"
                      />
                      <input
                        type="text"
                        value={draft.officer}
                        onChange={(e) =>
                          setAssignInputs((prev) => ({
                            ...prev,
                            [item.complaint_id]: { ...draft, officer: e.target.value },
                          }))
                        }
                        placeholder="Officer ID"
                        className="w-28 rounded border border-slate-300 bg-white px-2 py-1"
                      />
                      <button
                        type="button"
                        disabled={submitting || !draft.dept.trim()}
                        onClick={() => {
                          if (!session?.accessToken) return;
                          setSubmitting(true);
                          setError(null);
                          void apiFetch(`/complaints/${item.complaint_id}/assign`, {
                            method: "POST",
                            token: session.accessToken,
                            body: {
                              department_code: draft.dept.trim(),
                              officer_id: draft.officer.trim() || null,
                              reason: `Supervisor assignment by ${session.actorId}`,
                            },
                            onUnauthorized: logout,
                          })
                            .then(() => loadSupervisorData())
                            .catch((err) => {
                              setError(
                                err instanceof ApiError ? err.message : "Failed to assign complaint.",
                              );
                            })
                            .finally(() => setSubmitting(false));
                        }}
                        className="rounded bg-slate-900 text-white px-3 py-1 font-semibold disabled:opacity-50"
                      >
                        Assign
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      </div>
    </AppShell>
  );
}
