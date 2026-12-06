"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Layers, PlusCircle } from "lucide-react";
import { AppShell } from "@/components/AppShell";
import { RiskBadge } from "@/components/StatusBadge";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { IncidentRecord } from "@/lib/types";

interface IncidentMemberItem {
  complaint_id: string;
  originating_channel: string;
  masked_user_ref: string;
  category_label: string;
  location: string;
  status: string;
  relationship_type: string;
  similarity_score: number | null;
}

interface IncidentRiskSummary {
  incident_id: string;
  linked_complaint_count: number;
  recent_24h_count: number;
  recent_7d_count: number;
  overdue_linked_complaints: number;
  sensitive_case_involved: boolean;
  spike_detected: boolean;
  recurrence_risk: string;
  summary: string;
}

export default function IncidentsPage() {
  const { session, logout, eventSeq } = useAuth();
  const [incidents, setIncidents] = useState<IncidentRecord[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [members, setMembers] = useState<IncidentMemberItem[]>([]);
  const [risk, setRisk] = useState<IncidentRiskSummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const [newTitle, setNewTitle] = useState("");
  const [newCategory, setNewCategory] = useState("hostel_dining");
  const [newJurisdiction, setNewJurisdiction] = useState("Pune District");
  const [newLocality, setNewLocality] = useState("");
  const [newInitialComplaintId, setNewInitialComplaintId] = useState("");
  const [linkComplaintId, setLinkComplaintId] = useState("");
  const [linkReason, setLinkReason] = useState("Verified matching civic issue in locality.");

  const loadIncidents = useCallback(async () => {
    if (!session?.accessToken) return;
    try {
      const res = await apiFetch<{ items: IncidentRecord[] }>("/incidents?limit=50", {
        token: session.accessToken,
        onUnauthorized: logout,
      });
      setIncidents(res.items);
      if (res.items.length > 0) {
        setSelectedId((prev) => prev || res.items[0].incident_id);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load incidents.");
    }
  }, [session?.accessToken, logout]);

  const loadIncidentDetail = useCallback(
    async (incId: string) => {
      if (!session?.accessToken) return;
      try {
        const [memRes, riskRes] = await Promise.all([
          apiFetch<{ items: IncidentMemberItem[] }>(`/incidents/${incId}/complaints`, {
            token: session.accessToken,
            onUnauthorized: logout,
          }),
          apiFetch<IncidentRiskSummary>(`/incidents/${incId}/risk`, {
            token: session.accessToken,
            onUnauthorized: logout,
          }),
        ]);
        setMembers(memRes.items);
        setRisk(riskRes);
      } catch (err) {
        setError(err instanceof ApiError ? err.message : "Failed to inspect incident members.");
      }
    },
    [session?.accessToken, logout],
  );

  useEffect(() => {
    void loadIncidents();
  }, [loadIncidents, eventSeq]);

  useEffect(() => {
    if (selectedId) void loadIncidentDetail(selectedId);
  }, [selectedId, loadIncidentDetail]);

  const createIncident = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!session?.accessToken || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const initId = newInitialComplaintId.trim().toUpperCase();
      const created = await apiFetch<IncidentRecord>("/incidents", {
        method: "POST",
        token: session.accessToken,
        body: {
          title: newTitle,
          category_code: newCategory,
          jurisdiction: newJurisdiction,
          locality: newLocality || null,
          ...(initId ? { initial_complaint_id: initId } : {}),
        },
        onUnauthorized: logout,
      });
      setNewTitle("");
      setNewInitialComplaintId("");
      setSelectedId(created.incident_id);
      await loadIncidents();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to create incident.");
    } finally {
      setSubmitting(false);
    }
  };

  const linkComplaint = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!session?.accessToken || !selectedId || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      await apiFetch(`/incidents/${selectedId}/complaints`, {
        method: "POST",
        token: session.accessToken,
        body: {
          complaint_id: linkComplaintId.trim().toUpperCase(),
          relationship_type: "duplicate",
          linking_reason: linkReason,
        },
        onUnauthorized: logout,
      });
      setLinkComplaintId("");
      await loadIncidents();
      await loadIncidentDetail(selectedId);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to link complaint.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AppShell
      allowedRoles={["officer", "supervisor", "admin"]}
      title="Recurring Civic Incidents"
      subtitle="Group related grievances non-destructively while preserving every citizen's individual complaint record and ID."
    >
      {error && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="space-y-4">
          <form
            onSubmit={createIncident}
            className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm space-y-2.5 text-xs"
          >
            <div className="flex items-center gap-1.5 font-bold text-sm text-slate-900">
              <PlusCircle className="w-4 h-4 text-sky-700" />
              New Incident Cluster
            </div>
            <input
              type="text"
              required
              minLength={5}
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              placeholder="Incident cluster title..."
              className="w-full rounded border border-slate-300 px-2.5 py-1.5"
            />
            <div className="grid grid-cols-2 gap-2">
              <input
                type="text"
                required
                value={newCategory}
                onChange={(e) => setNewCategory(e.target.value)}
                placeholder="Category code"
                className="rounded border border-slate-300 px-2.5 py-1.5"
              />
              <input
                type="text"
                required
                value={newJurisdiction}
                onChange={(e) => setNewJurisdiction(e.target.value)}
                placeholder="Jurisdiction"
                className="rounded border border-slate-300 px-2.5 py-1.5"
              />
            </div>
            <input
              type="text"
              value={newLocality}
              onChange={(e) => setNewLocality(e.target.value)}
              placeholder="Locality (optional)"
              className="w-full rounded border border-slate-300 px-2.5 py-1.5"
            />
            <input
              type="text"
              required={session?.role !== "admin"}
              value={newInitialComplaintId}
              onChange={(e) => setNewInitialComplaintId(e.target.value)}
              placeholder={
                session?.role === "admin"
                  ? "Initial Complaint ID (optional HF-YYYY-XXXXXXXX)"
                  : "Initial Complaint ID (required HF-YYYY-XXXXXXXX)"
              }
              className="w-full rounded border border-slate-300 px-2.5 py-1.5 font-mono uppercase"
            />
            <button
              type="submit"
              disabled={submitting}
              className="w-full rounded-lg bg-sky-700 text-white py-2 font-semibold cursor-pointer disabled:opacity-50"
            >
              Create Cluster
            </button>
          </form>

          <div className="bg-white rounded-xl border border-slate-200 divide-y divide-slate-100 shadow-sm">
            {incidents.length === 0 ? (
              <div className="p-4 text-xs text-slate-500">No incident clusters created yet.</div>
            ) : (
              incidents.map((inc) => (
                <button
                  key={inc.incident_id}
                  onClick={() => setSelectedId(inc.incident_id)}
                  className={`w-full text-left p-3.5 text-xs transition cursor-pointer ${
                    selectedId === inc.incident_id ? "bg-sky-50" : "hover:bg-slate-50"
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="font-mono font-bold text-sky-900">
                      {inc.incident_reference}
                    </span>
                    <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-700 tabular-nums">
                      {inc.complaint_count} linked
                    </span>
                  </div>
                  <div className="font-medium text-slate-800 mt-1">{inc.title}</div>
                  <div className="text-slate-500 mt-0.5">
                    {inc.jurisdiction} &bull; {inc.category_code}
                  </div>
                </button>
              ))
            )}
          </div>
        </div>

        <section className="lg:col-span-2 bg-white rounded-xl border border-slate-200 p-6 shadow-sm space-y-5">
          {!selectedId ? (
            <div className="text-sm text-slate-500 text-center py-8">
              Select an incident cluster to inspect linked complaints and recurrence signals.
            </div>
          ) : (
            <>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2">
                  <Layers className="w-5 h-5 text-indigo-700" />
                  <h2 className="text-base font-bold text-slate-900">Linked Grievances</h2>
                </div>
                {risk && <RiskBadge value={risk.recurrence_risk} />}
              </div>

              {risk && (
                <div className="rounded-lg bg-slate-50 border border-slate-200 p-3.5 text-xs space-y-1">
                  <div className="font-semibold text-slate-800">{risk.summary}</div>
                  <div className="text-slate-600 tabular-nums">
                    24h velocity: {risk.recent_24h_count} &bull; 7d velocity: {risk.recent_7d_count}{" "}
                    &bull; Overdue members: {risk.overdue_linked_complaints}
                  </div>
                </div>
              )}

              <form onSubmit={linkComplaint} className="flex flex-wrap gap-2 text-xs">
                <input
                  type="text"
                  required
                  value={linkComplaintId}
                  onChange={(e) => setLinkComplaintId(e.target.value)}
                  placeholder="HF-2026-XXXXXXXX"
                  className="rounded border border-slate-300 px-3 py-1.5 font-mono uppercase"
                />
                <input
                  type="text"
                  required
                  value={linkReason}
                  onChange={(e) => setLinkReason(e.target.value)}
                  placeholder="Linking reason..."
                  className="flex-1 min-w-[200px] rounded border border-slate-300 px-3 py-1.5"
                />
                <button
                  type="submit"
                  disabled={submitting}
                  className="px-4 py-1.5 rounded bg-indigo-700 text-white font-semibold cursor-pointer disabled:opacity-50"
                >
                  Link Complaint
                </button>
              </form>

              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-200 text-slate-500 uppercase">
                    <tr>
                      <th className="py-2 pr-3">Complaint ID</th>
                      <th className="py-2 pr-3">Channel &amp; Masked Citizen</th>
                      <th className="py-2 pr-3">Location</th>
                      <th className="py-2 pr-3">Relation</th>
                      <th className="py-2 pr-3">Status</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {members.map((m) => (
                      <tr key={m.complaint_id}>
                        <td className="py-2.5 pr-3 font-mono font-semibold text-sky-800">
                          <Link
                            href={`/dashboard/complaints/${m.complaint_id}`}
                            className="hover:underline"
                          >
                            {m.complaint_id}
                          </Link>
                        </td>
                        <td className="py-2.5 pr-3">
                          {m.originating_channel} ({m.masked_user_ref})
                        </td>
                        <td className="py-2.5 pr-3">{m.location}</td>
                        <td className="py-2.5 pr-3 capitalize">{m.relationship_type}</td>
                        <td className="py-2.5 pr-3 capitalize">{m.status.replace(/_/g, " ")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </section>
      </div>
    </AppShell>
  );
}
