"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { AppShell } from "@/components/AppShell";
import { RiskBadge, StatusBadge } from "@/components/StatusBadge";
import { KpiRow, KpiSkeleton, ListSkeleton, Notice, SectionTitle } from "@/components/ui";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { plural, timeLeft } from "@/lib/format";
import { useMasterLists } from "@/lib/masterLists";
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
  const { categoryName, departmentName } = useMasterLists();
  const [error, setError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    if (!session?.accessToken) return;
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
        apiFetch<{ items: StaffComplaintListItem[] }>("/staff/complaints?limit=100", {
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
      setError(null);
      setSummary(sumRes);
      setSlaOverview(slaRes);
      setQueue(queueRes.items);
      setRecs(recRes.items);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "We could not load the overview. Please try again.");
    }
  }, [session?.accessToken, logout]);

  useEffect(() => {
    void loadData();
  }, [loadData, eventSeq]);

  const complaints = new Map(queue.map((item) => [item.complaint_id, item]));
  const actFirst = [...(slaOverview?.items ?? [])]
    .sort(
      (a, b) =>
        Number(b.is_already_overdue) - Number(a.is_already_overdue) ||
        a.hours_remaining - b.hours_remaining,
    )
    .slice(0, 8);
  const toReview = summary?.awaiting_human_review ?? 0;
  const risks = Object.entries(slaOverview?.risk_distribution ?? {});
  const riskMax = Math.max(1, ...risks.map(([, count]) => count));

  return (
    <AppShell
      allowedRoles={["officer", "supervisor", "admin"]}
      title={
        !summary
          ? "Overview"
          : toReview > 0
            ? `${plural(toReview, "complaint needs", "complaints need")} a person to decide`
            : "No complaint is waiting for a decision"
      }
      subtitle={
        summary &&
        `${plural(summary.open_complaints, "complaint")} open, ${summary.resolved_complaints} finished.`
      }
      action={
        toReview > 0 ? (
          <Link href="/dashboard/complaints?review=1" className="btn btn-primary">
            Review {toReview === 1 ? "it" : `these ${toReview}`}
          </Link>
        ) : undefined
      }
    >
      {error && (
        <Notice tone="error" onRetry={() => void loadData()}>
          {error}
        </Notice>
      )}

      {!summary || !slaOverview ? (
        !error && (
          <>
            <KpiSkeleton count={5} />
            <ListSkeleton rows={5} label="Loading complaints" />
          </>
        )
      ) : (
        <>
          <KpiRow
            label="Key figures"
            items={[
              {
                label: "Overdue",
                value: summary.overdue_complaints,
                note: "Open past the target time",
                alarm: summary.overdue_complaints > 0,
                link: { href: "/dashboard/complaints?target=overdue", label: "See overdue" },
              },
              {
                label: "Due soon",
                value: slaOverview.approaching_sla_deadline_count,
                note: "Less than 24 hours left",
                link: { href: "#act-first", label: "See the order" },
              },
              {
                label: "Likely to be late",
                value: summary.high_risk_complaints,
                note: "High or critical risk. Experimental estimate",
                link: { href: "/dashboard/complaints?target=high_risk", label: "See at risk" },
              },
              {
                label: "Reopened by citizens",
                value: summary.reopened_complaints,
                note: "The citizen said it was not fixed",
                link: { href: "/dashboard/complaints?status=reopened", label: "See reopened" },
              },
              {
                label: "Active incidents",
                value: summary.active_incidents,
                note: "Several complaints about one problem",
                link: { href: "/dashboard/incidents", label: "See incidents" },
              },
            ]}
          />

          <div className="grid gap-x-16 gap-y-12 xl:grid-cols-[minmax(0,2.1fr)_minmax(0,1fr)]">
            <section id="act-first" className="scroll-mt-24">
              <SectionTitle
                action={
                  <Link href="/dashboard/complaints" className="text-link py-1 font-medium">
                    See all complaints
                  </Link>
                }
              >
                Act on these first
              </SectionTitle>
              {actFirst.length === 0 ? (
                <p className="mt-4 text-[17px] text-iron">
                  No open complaints. New ones appear here as they arrive.
                </p>
              ) : (
                <ul className="mt-3 divide-y divide-brand-100">
                  {actFirst.map((item) => {
                    const row = complaints.get(item.complaint_id);
                    return (
                      <li
                        key={item.complaint_id}
                        className="grid gap-x-8 gap-y-1.5 py-5 md:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)_minmax(0,0.9fr)]"
                      >
                        <div>
                          <Link
                            href={`/dashboard/complaints/${item.complaint_id}`}
                            className="text-[18px] leading-6 font-semibold underline-offset-4 hover:underline"
                          >
                            {categoryName(item.category_code, row?.category_label)}
                          </Link>
                          <p className="mt-0.5 text-[16px] text-iron">
                            {row?.location && `${row.location}, `}
                            <span className="tabular-nums">{item.complaint_id}</span>
                          </p>
                        </div>
                        <div className="text-[16px]">
                          <StatusBadge value={item.status} />
                          <p className="mt-0.5 text-iron">
                            {departmentName(row?.assigned_department_code) ?? "No department yet"}
                          </p>
                        </div>
                        <div className="text-[16px]">
                          <p
                            className={`font-semibold tabular-nums ${item.is_already_overdue ? "text-danger" : ""}`}
                          >
                            {timeLeft(item.hours_remaining)}
                          </p>
                          <p className="mt-0.5 text-iron">
                            Late risk: <RiskBadge value={item.prediction.risk_level} />
                          </p>
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>

            <div className="space-y-12">
              <section>
                <SectionTitle>Risk of being late</SectionTitle>
                <p className="mt-1.5 text-[16px] leading-6 text-iron">
                  Open complaints by estimated risk. Learned from synthetic past cases, so use it as
                  a hint only.
                </p>
                <dl className="mt-5 space-y-3 text-[16px]">
                  {risks.map(([band, count]) => (
                    <div key={band} className="grid grid-cols-[132px_minmax(0,1fr)] items-center gap-4">
                      <dt>
                        <RiskBadge value={band} />
                      </dt>
                      <dd className="flex items-center gap-3 font-semibold tabular-nums">
                        <span
                          aria-hidden
                          className="h-5 rounded-r-[4px] bg-brand"
                          style={{ width: `${(count / riskMax) * 80}%` }}
                        />
                        {count}
                      </dd>
                    </div>
                  ))}
                </dl>
              </section>

              <section>
                <SectionTitle>Suggestions to review</SectionTitle>
                {recs.length === 0 ? (
                  <p className="mt-3 text-[17px] leading-7 text-iron">
                    No suggestions waiting. The system adds one when it sees a likely delay or a
                    repeat problem.
                  </p>
                ) : (
                  <ul className="mt-2 divide-y divide-brand-100">
                    {recs.map((rec) => (
                      <li key={rec.recommendation_id} className="py-4 text-[16px] leading-6">
                        <p className="text-[17px] font-semibold">{rec.title}</p>
                        <p className="mt-1 text-iron">{rec.reason}</p>
                        {rec.complaint_id && (
                          <Link
                            href={`/dashboard/complaints/${rec.complaint_id}`}
                            className="text-link mt-1 inline-block py-1 font-medium"
                          >
                            Open {rec.complaint_id}
                          </Link>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            </div>
          </div>
        </>
      )}
    </AppShell>
  );
}
