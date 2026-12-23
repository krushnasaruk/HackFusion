"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Filter, RefreshCw, Search } from "lucide-react";
import { AppShell } from "@/components/AppShell";
import { RiskBadge, StatusBadge } from "@/components/StatusBadge";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import {
  Channel,
  ComplaintStatus,
  RoutingStatus,
  StaffComplaintListItem,
} from "@/lib/types";

export default function ComplaintManagementPage() {
  const { session, logout, eventSeq } = useAuth();
  const [items, setItems] = useState<StaffComplaintListItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<ComplaintStatus | "">("");
  const [channelFilter, setChannelFilter] = useState<Channel | "">("");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [departmentFilter, setDepartmentFilter] = useState("");
  const [officerFilter, setOfficerFilter] = useState("");
  const [routingFilter, setRoutingFilter] = useState<RoutingStatus | "">("");
  const [urgencyFilter, setUrgencyFilter] = useState("");
  const [slaFilter, setSlaFilter] = useState("");
  const [humanReviewOnly, setHumanReviewOnly] = useState(false);

  const fetchComplaints = useCallback(
    async (silent = false) => {
      if (!session?.accessToken) return;
      if (!silent) {
        setLoading(true);
      }
      setError(null);
      const params = new URLSearchParams({ limit: "100" });
      if (search.trim()) params.set("search", search.trim());
      if (statusFilter) params.set("status", statusFilter);
      if (channelFilter) params.set("originating_channel", channelFilter);
      if (categoryFilter.trim()) params.set("category_code", categoryFilter.trim());
      if (departmentFilter.trim()) params.set("department_code", departmentFilter.trim());
      if (officerFilter.trim()) params.set("assigned_officer_id", officerFilter.trim());
      if (routingFilter) params.set("routing_status", routingFilter);
      if (urgencyFilter) params.set("urgency", urgencyFilter);
      if (slaFilter) params.set("sla_state", slaFilter);
      if (humanReviewOnly) params.set("requires_human_review", "true");

      try {
        const res = await apiFetch<{ items: StaffComplaintListItem[] }>(
          `/staff/complaints?${params.toString()}`,
          {
            token: session.accessToken,
            onUnauthorized: logout,
          },
        );
        setItems(res.items);
      } catch (err) {
        if (!silent) {
          setError(err instanceof ApiError ? err.message : "Failed to fetch grievance queue.");
        }
      } finally {
        if (!silent) {
          setLoading(false);
        }
      }
    },
    [
      session?.accessToken,
      logout,
      search,
      statusFilter,
      channelFilter,
      categoryFilter,
      departmentFilter,
      officerFilter,
      routingFilter,
      urgencyFilter,
      slaFilter,
      humanReviewOnly,
    ],
  );

  useEffect(() => {
    void fetchComplaints(false);
  }, [fetchComplaints, eventSeq]);

  // Poll cleanly even when SSE is connected so out-of-process Telegram polling updates appear live
  useEffect(() => {
    if (!session?.accessToken) return;
    const timer = setInterval(() => {
      void fetchComplaints(true);
    }, 15000);
    return () => clearInterval(timer);
  }, [session?.accessToken, fetchComplaints]);

  return (
    <AppShell
      allowedRoles={["officer", "supervisor", "admin"]}
      title="Complaint Management"
      subtitle="Search, filter, inspect policy gates, and open individual operational workspaces."
    >
      <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-800">
            <Filter className="w-4 h-4 text-sky-700" />
            <span>Operational Filters</span>
          </div>
          <button
            onClick={() => void fetchComplaints(false)}
            className="inline-flex items-center gap-1.5 text-xs font-medium px-3 py-1.5 rounded-lg border border-slate-300 bg-white hover:bg-slate-50 cursor-pointer"
          >
            <RefreshCw className="w-3.5 h-3.5" />
            Refresh
          </button>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
          <div className="relative">
            <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-2.5" />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search ID, text, location..."
              className="w-full pl-8 pr-3 py-2 rounded-lg border border-slate-300"
            />
          </div>

          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value as ComplaintStatus | "")}
            className="rounded-lg border border-slate-300 px-3 py-2 bg-white"
          >
            <option value="">All Statuses</option>
            <option value="awaiting_review">Awaiting Review</option>
            <option value="under_review">Under Review</option>
            <option value="clarification_requested">Clarification Requested</option>
            <option value="resolution_proposed">Resolution Proposed</option>
            <option value="resolved">Resolved</option>
            <option value="reopened">Reopened</option>
            <option value="closed">Closed</option>
          </select>

          <select
            value={channelFilter}
            onChange={(e) => setChannelFilter(e.target.value as Channel | "")}
            className="rounded-lg border border-slate-300 px-3 py-2 bg-white"
          >
            <option value="">All Channels</option>
            <option value="telegram">Telegram</option>
            <option value="whatsapp">WhatsApp</option>
            <option value="web">Web</option>
            <option value="api">API</option>
          </select>

          <select
            value={urgencyFilter}
            onChange={(e) => setUrgencyFilter(e.target.value)}
            className="rounded-lg border border-slate-300 px-3 py-2 bg-white"
          >
            <option value="">All Priorities</option>
            <option value="low">Low</option>
            <option value="normal">Normal</option>
            <option value="high">High</option>
            <option value="urgent">Urgent</option>
          </select>

          <input
            type="text"
            value={categoryFilter}
            onChange={(e) => setCategoryFilter(e.target.value)}
            placeholder="Category code (e.g. hostel_dining)"
            className="rounded-lg border border-slate-300 px-3 py-2"
          />

          <div className="flex gap-1.5">
            <input
              type="text"
              value={departmentFilter}
              onChange={(e) => setDepartmentFilter(e.target.value)}
              placeholder="Department code or __unassigned__"
              className="w-full rounded-lg border border-slate-300 px-3 py-2"
            />
            <button
              type="button"
              onClick={() =>
                setDepartmentFilter((prev) => (prev === "__unassigned__" ? "" : "__unassigned__"))
              }
              className={`shrink-0 rounded-lg border px-2.5 py-2 font-medium cursor-pointer ${
                departmentFilter === "__unassigned__"
                  ? "bg-amber-100 border-amber-300 text-amber-900"
                  : "bg-slate-50 border-slate-300 text-slate-700"
              }`}
              title="Toggle Unassigned / Pending Routing queue"
            >
              Unassigned
            </button>
          </div>

          <select
            value={slaFilter}
            onChange={(e) => setSlaFilter(e.target.value)}
            className="rounded-lg border border-slate-300 px-3 py-2 bg-white"
          >
            <option value="">All SLA States</option>
            <option value="overdue">Already Overdue</option>
            <option value="high_risk">High / Critical Breach Risk</option>
          </select>

          <select
            value={routingFilter}
            onChange={(e) => setRoutingFilter(e.target.value as RoutingStatus | "")}
            className="rounded-lg border border-slate-300 px-3 py-2 bg-white"
          >
            <option value="">All Routing States</option>
            <option value="assigned">Assigned (Dept &amp; Officer)</option>
            <option value="awaiting_officer">Awaiting Officer</option>
            <option value="pending_routing">Pending Routing (Unmapped)</option>
          </select>

          <div className="flex gap-1.5">
            <input
              type="text"
              value={officerFilter}
              onChange={(e) => setOfficerFilter(e.target.value)}
              placeholder="Officer ID filter..."
              className="w-full rounded-lg border border-slate-300 px-3 py-2"
            />
            {session?.actorId && (
              <button
                type="button"
                onClick={() =>
                  setOfficerFilter((prev) =>
                    prev === session.actorId ? "" : session.actorId,
                  )
                }
                className={`shrink-0 rounded-lg border px-2.5 py-2 font-medium cursor-pointer ${
                  officerFilter === session.actorId
                    ? "bg-sky-100 border-sky-300 text-sky-900"
                    : "bg-slate-50 border-slate-300 text-slate-700"
                }`}
                title="Toggle My Assigned Complaints"
              >
                Mine
              </button>
            )}
          </div>

          <label className="inline-flex items-center gap-2 px-3 py-2 rounded-lg border border-slate-200 bg-slate-50 cursor-pointer">
            <input
              type="checkbox"
              checked={humanReviewOnly}
              onChange={(e) => setHumanReviewOnly(e.target.checked)}
            />
            <span>Human Review Required Only</span>
          </label>
        </div>
      </section>

      {error && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}

      <section className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
        {loading ? (
          <div className="p-8 text-center text-sm text-slate-500">Loading grievance records...</div>
        ) : items.length === 0 ? (
          <div className="p-8 text-center text-sm text-slate-500">
            No complaints matched the selected filter criteria.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 border-b border-slate-200 text-slate-600 uppercase">
                <tr>
                  <th className="py-3 px-4">Complaint ID</th>
                  <th className="py-3 px-4">Channel &amp; Reporter</th>
                  <th className="py-3 px-4">Category &amp; Dept</th>
                  <th className="py-3 px-4">Location</th>
                  <th className="py-3 px-4">Status &amp; Policy</th>
                  <th className="py-3 px-4">SLA Forecast</th>
                  <th className="py-3 px-4">Submitted</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {items.map((row) => (
                  <tr key={row.complaint_id} className="hover:bg-slate-50">
                    <td className="py-3 px-4 font-mono font-semibold text-sky-800 whitespace-nowrap">
                      <Link
                        href={`/dashboard/complaints/${row.complaint_id}`}
                        className="hover:underline"
                      >
                        {row.complaint_id}
                      </Link>
                      {row.incident_id && (
                        <div className="text-[10px] text-indigo-700 font-sans mt-0.5">
                          Linked Incident
                        </div>
                      )}
                    </td>
                    <td className="py-3 px-4">
                      <div className="capitalize font-medium text-slate-800">
                        {row.originating_channel} ({row.language})
                      </div>
                      <div className="text-slate-500 font-mono">{row.masked_reporter_ref}</div>
                    </td>
                    <td className="py-3 px-4">
                      <div className="font-medium text-slate-800">{row.category_label}</div>
                      <div className="text-slate-500">
                        {row.assigned_department_code || "Unassigned"}
                        {row.assigned_officer_id ? ` / ${row.assigned_officer_id}` : ""} &bull;{" "}
                        {row.urgency}
                      </div>
                      {row.routing_status && (
                        <span
                          className={`inline-block mt-1 rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                            row.routing_status === "pending_routing"
                              ? "bg-amber-100 text-amber-900"
                              : row.routing_status === "awaiting_officer"
                                ? "bg-orange-100 text-orange-900"
                                : "bg-emerald-100 text-emerald-800"
                          }`}
                        >
                          {row.routing_status.replace("_", " ")}
                        </span>
                      )}
                    </td>
                    <td className="py-3 px-4 text-slate-700">{row.location}</td>
                    <td className="py-3 px-4 space-y-1">
                      <StatusBadge value={row.status} />
                      {row.sentiment_label && (
                        <div className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-semibold bg-slate-100 text-slate-700">
                          <span>Sentiment: {row.sentiment_label.replace("_", " ")}</span>
                          {typeof row.sentiment_confidence === "number" && (
                            <span className="text-slate-500">
                              ({Math.round(row.sentiment_confidence * 100)}%)
                            </span>
                          )}
                        </div>
                      )}
                      {row.is_sensitive && (
                        <div className="text-[10px] font-bold text-rose-700 uppercase">
                          Sensitive &bull; Human Review
                        </div>
                      )}
                    </td>
                    <td className="py-3 px-4 space-y-1">
                      <RiskBadge value={row.sla_risk_level} />
                      {row.is_already_overdue && (
                        <div className="text-[10px] font-bold text-rose-700">Already Overdue</div>
                      )}
                    </td>
                    <td className="py-3 px-4 text-slate-500 whitespace-nowrap">
                      {new Date(row.created_at).toLocaleDateString()}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </AppShell>
  );
}
