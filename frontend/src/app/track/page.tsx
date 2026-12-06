"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { AppShell } from "@/components/AppShell";
import { StatusBadge } from "@/components/StatusBadge";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { CitizenComplaintSummary } from "@/lib/types";

export default function CitizenTrackingListPage() {
  const { session, logout, eventSeq } = useAuth();
  const [items, setItems] = useState<CitizenComplaintSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadComplaints = useCallback(async () => {
    if (!session?.accessToken) return;
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch<{ items: CitizenComplaintSummary[] }>("/citizen/complaints", {
        token: session.accessToken,
        onUnauthorized: logout,
      });
      setItems(res.items);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to fetch your grievances.");
    } finally {
      setLoading(false);
    }
  }, [session?.accessToken, logout]);

  useEffect(() => {
    void loadComplaints();
  }, [loadComplaints, eventSeq]);

  return (
    <AppShell
      allowedRoles={["student"]}
      title="My Grievance Tracker"
      subtitle="Ownership-verified view of your grievances submitted across Telegram, WhatsApp, and Web."
    >
      {error && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}

      <div className="flex justify-end mb-4">
        <Link
          href="/track/new"
          className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-semibold text-white hover:bg-slate-800"
        >
          + Submit New Grievance
        </Link>
      </div>

      {loading ? (
        <div className="bg-white rounded-xl border border-slate-200 p-8 text-center text-sm text-slate-500">
          Loading your grievances...
        </div>
      ) : items.length === 0 ? (
        <div className="bg-white rounded-xl border border-slate-200 p-8 text-center text-sm text-slate-500">
          No grievances linked to this authenticated identity.
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {items.map((item) => (
            <Link
              key={item.complaint_id}
              href={`/track/${item.complaint_id}`}
              className="block bg-white rounded-xl border border-slate-200 p-5 shadow-sm hover:border-sky-400 transition space-y-2.5"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono font-bold text-sky-900">{item.complaint_id}</span>
                <StatusBadge value={item.status} />
              </div>
              <div className="text-sm font-semibold text-slate-900">{item.category_label}</div>
              <div className="text-xs text-slate-600">
                Location: {item.location} &bull; Channel: {item.originating_channel}
              </div>
              {item.resolution_summary && (
                <div className="text-xs rounded bg-indigo-50 border border-indigo-200 p-2 text-indigo-900">
                  Proposed resolution: {item.resolution_summary}
                </div>
              )}
              <div className="text-[11px] text-slate-400 flex justify-between pt-1 border-t border-slate-100">
                <span>Updated {new Date(item.updated_at).toLocaleString()}</span>
                <span className="text-sky-700 font-medium">Open tracker &rarr;</span>
              </div>
            </Link>
          ))}
        </div>
      )}
    </AppShell>
  );
}
