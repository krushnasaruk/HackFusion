"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  FileWarning,
  Layers,
  RefreshCw,
  ShieldAlert,
} from "lucide-react";
import { AppShell } from "@/components/AppShell";
import { RiskBadge, StatusBadge } from "@/components/StatusBadge";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import {
  OfficerDashboardSummary,
  ProactiveRecommendation,
  SLAOverviewResponse,
  StaffComplaintListItem,
} from "@/lib/types";

export default function OfficerDashboardPage() {
  const { session, logout, eventSeq } = useAuth();
  const [summary, setSummary] = useState<OfficerDashboardSummary | null>(null);
  const [slaOverview, setSlaOverview] = useState<SLAOverviewResponse | null>(null);
  const [queue, setQueue] = useState<StaffComplaintListItem[]>([]);
  const [recs, setRecs] = useState<ProactiveRecommendation[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadData = useCallback(
    async (silent = false) => {
      if (!session?.accessToken) return;
      if (!silent) {
        setLoading(true);
      }
      setError(null);
      try {
        const [sumRes, slaRes, queueRes, recRes] = await Promise.all([
          apiFetch<OfficerDashboardSummary>("/staff/dashboard/summary", {
            token: session.accessToken,
            onUnauthorized: logout,
          }),
          apiFetch<SLAOverviewResponse>("/analytics/sla", {
            token: session.accessToken,
            onUnauthorized: logout,
          }),
          apiFetch<{ items: StaffComplaintListItem[] }>("/staff/complaints?limit=8", {
            token: session.accessToken,
            onUnauthorized: logout,
          }),
          apiFetch<{ items: ProactiveRecommendation[] }>(
            "/recommendations?status=pending_review&limit=6",
            {
              token: session.accessToken,
              onUnauthorized: logout,
            },
          ),
        ]);
        setSummary(sumRes);
        setSlaOverview(slaRes);
        setQueue(queueRes.items);
        setRecs(recRes.items);
      } catch (err) {
        if (!silent) {
          setError(err instanceof ApiError ? err.message : "Failed to load dashboard metrics.");
        }
      } finally {
        if (!silent) {
          setLoading(false);
        }
      }
    },
    [session?.accessToken, logout],
  );

  useEffect(() => {
    void loadData(false);
  }, [loadData, eventSeq]);

  // Poll cleanly so cross-process Telegram long-polling complaints appear without manual reload
  useEffect(() => {
    if (!session?.accessToken) return;
    const timer = setInterval(() => {
      void loadData(true);
    }, 15000);
    return () => clearInterval(timer);
  }, [session?.accessToken, loadData]);

  const kpis = summary
    ? [
        { label: "Total Complaints", value: summary.total_complaints, icon: Layers, tone: "text-slate-900" },
        { label: "Open Grievances", value: summary.open_complaints, icon: Clock, tone: "text-sky-700" },
        { label: "Pending Intake/Clarification", value: summary.pending_complaints, icon: FileWarning, tone: "text-amber-700" },
        { label: "Resolved / Closed", value: summary.resolved_complaints, icon: CheckCircle2, tone: "text-emerald-700" },
        { label: "Already Overdue", value: summary.overdue_complaints, icon: AlertTriangle, tone: "text-rose-700" },
        { label: "Predicted High/Critical Risk", value: summary.high_risk_complaints, icon: ShieldAlert, tone: "text-orange-700" },
        { label: "Active Incidents", value: summary.active_incidents, icon: Layers, tone: "text-indigo-700" },
        { label: "Awaiting Human Review", value: summary.awaiting_human_review, icon: ShieldAlert, tone: "text-violet-700" },
      ]
    : [];

  const totalRiskSamples = slaOverview
    ? Object.values(slaOverview.risk_distribution).reduce((acc, n) => acc + n, 0)
    : 0;

  return (
    <AppShell
      allowedRoles={["officer", "supervisor", "admin"]}
      title="Officer Operational Overview"
      subtitle="Live metrics served strictly from unified grievance, policy, incident, and predictive APIs."
    >
      {error && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}

      {loading && !summary ? (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          {Array.from({ length: 8 }).map((_, idx) => (
            <div key={idx} className="h-24 rounded-xl bg-white border border-slate-200 animate-pulse" />
          ))}
        </div>
      ) : (
        <>
          <section className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
            {kpis.map((card) => {
              const Icon = card.icon;
              return (
                <div
                  key={card.label}
                  className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm flex items-start justify-between"
                >
                  <div>
                    <p className="text-xs font-medium text-slate-500">{card.label}</p>
                    <p className={`text-2xl font-bold tabular-nums mt-1 ${card.tone}`}>
                      {card.value}
                    </p>
                  </div>
                  <div className="p-2 rounded-lg bg-slate-50 border border-slate-100">
                    <Icon className={`w-4 h-4 ${card.tone}`} />
                  </div>
                </div>
              );
            })}
          </section>

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            <section className="lg:col-span-2 bg-white rounded-xl border border-slate-200 p-5 shadow-sm">
              <div className="flex items-center justify-between mb-4">
                <div>
                  <h2 className="text-base font-bold text-slate-900">Recent Grievance Queue</h2>
                  <p className="text-xs text-slate-500">
                    Multi-channel submissions unified across Telegram, WhatsApp, and Web.
                  </p>
                </div>
                <div className="flex items-center gap-3">
                  <button
                    type="button"
                    onClick={() => void loadData(false)}
                    className="inline-flex items-center gap-1 text-xs font-medium px-2.5 py-1 rounded-lg border border-slate-300 bg-white hover:bg-slate-50 cursor-pointer"
                  >
                    <RefreshCw className="w-3 h-3" />
                    Refresh
                  </button>
                  <Link
                    href="/dashboard/complaints"
                    className="text-xs font-semibold text-sky-700 hover:underline"
                  >
                    Open full queue &rarr;
                  </Link>
                </div>
              </div>

              {queue.some((item) => !item.assigned_department_code) && (
                <div className="mb-3 rounded-lg bg-amber-50 border border-amber-200 px-3 py-2 text-xs text-amber-900 flex items-center justify-between gap-2">
                  <span>
                    Unassigned / Pending Routing grievances await department assignment.
                  </span>
                  <Link
                    href="/dashboard/complaints"
                    className="font-semibold underline shrink-0"
                  >
                    Review queue
                  </Link>
                </div>
              )}

              {queue.length === 0 ? (
                <p className="text-sm text-slate-500 py-6 text-center">
                  No grievances recorded in your accessible queue.
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-200 text-slate-500 uppercase">
                      <tr>
                        <th className="py-2 pr-3">ID</th>
                        <th className="py-2 pr-3">Channel</th>
                        <th className="py-2 pr-3">Category &amp; Dept</th>
                        <th className="py-2 pr-3">Status</th>
                        <th className="py-2 pr-3">SLA Forecast</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {queue.map((item) => (
                        <tr key={item.complaint_id} className="hover:bg-slate-50">
                          <td className="py-2.5 pr-3 font-mono font-semibold text-sky-800">
                            <Link
                              href={`/dashboard/complaints/${item.complaint_id}`}
                              className="hover:underline"
                            >
                              {item.complaint_id}
                            </Link>
                          </td>
                          <td className="py-2.5 pr-3 capitalize">{item.originating_channel}</td>
                          <td className="py-2.5 pr-3">
                            <div className="font-medium text-slate-800">{item.category_label}</div>
                            <div className="text-[11px] text-slate-500">
                              {item.assigned_department_code || "Unassigned / Pending Routing"} &bull;{" "}
                              {item.urgency}
                            </div>
                          </td>
                          <td className="py-2.5 pr-3 space-y-1">
                            <StatusBadge value={item.status} />
                            {item.sentiment_label && (
                              <div className="text-[10px] text-slate-600">
                                Sentiment: {item.sentiment_label.replace("_", " ")}
                              </div>
                            )}
                          </td>
                          <td className="py-2.5 pr-3">
                            <div className="flex items-center gap-1.5">
                              <RiskBadge value={item.sla_risk_level} />
                              {item.is_already_overdue && (
                                <span className="text-[10px] font-bold text-rose-700 uppercase">
                                  Overdue
                                </span>
                              )}
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            <section className="space-y-6">
              <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm">
                <div className="flex items-center justify-between mb-3">
                  <h2 className="text-sm font-bold text-slate-900">SLA Risk Distribution</h2>
                  {slaOverview?.is_experimental && (
                    <span className="text-[10px] px-2 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200 font-semibold">
                      Experimental Model
                    </span>
                  )}
                </div>
                {slaOverview && totalRiskSamples > 0 ? (
                  <div className="space-y-2.5">
                    {Object.entries(slaOverview.risk_distribution).map(([band, count]) => {
                      const pct = Math.round((count / Math.max(totalRiskSamples, 1)) * 100);
                      return (
                        <div key={band} className="space-y-1">
                          <div className="flex justify-between text-xs">
                            <span className="capitalize font-medium text-slate-700">
                              {band.replace(/_/g, " ")}
                            </span>
                            <span className="tabular-nums text-slate-500">
                              {count} ({pct}%)
                            </span>
                          </div>
                          <div className="h-2 rounded-full bg-slate-100 overflow-hidden">
                            <div
                              className="h-full bg-sky-600 rounded-full"
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                        </div>
                      );
                    })}
                    <p className="text-[11px] text-slate-500 pt-2 border-t border-slate-100">
                      {slaOverview.note}
                    </p>
                  </div>
                ) : (
                  <p className="text-xs text-slate-500">No active predictive samples yet.</p>
                )}
              </div>

              <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm">
                <h2 className="text-sm font-bold text-slate-900 mb-3">
                  Pending Proactive Recommendations
                </h2>
                {recs.length === 0 ? (
                  <p className="text-xs text-slate-500">No pending recommendations.</p>
                ) : (
                  <ul className="space-y-2.5 text-xs">
                    {recs.map((rec) => (
                      <li
                        key={rec.recommendation_id}
                        className="p-2.5 rounded-lg border border-slate-100 bg-slate-50 space-y-1"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-semibold text-slate-900">{rec.title}</span>
                          <RiskBadge value={rec.risk_level} />
                        </div>
                        <p className="text-slate-600 line-clamp-2">{rec.reason}</p>
                        {rec.complaint_id && (
                          <Link
                            href={`/dashboard/complaints/${rec.complaint_id}`}
                            className="inline-block text-sky-700 font-medium hover:underline"
                          >
                            Review {rec.complaint_id} &rarr;
                          </Link>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </section>
          </div>
        </>
      )}
    </AppShell>
  );
}
