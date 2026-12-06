"use client";

import React, { useCallback, useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { AppShell } from "@/components/AppShell";
import { StatusBadge } from "@/components/StatusBadge";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { CitizenComplaintDetail } from "@/lib/types";

export default function CitizenComplaintDetailPage() {
  const params = useParams<{ complaintId: string }>();
  const complaintId = String(params.complaintId || "");
  const { session, logout, eventSeq } = useAuth();

  const [detail, setDetail] = useState<CitizenComplaintDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [clarificationText, setClarificationText] = useState("");
  const [disputeReason, setDisputeReason] = useState("");

  const loadDetail = useCallback(async () => {
    if (!session?.accessToken || !complaintId) return;
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch<CitizenComplaintDetail>(`/citizen/complaints/${complaintId}`, {
        token: session.accessToken,
        onUnauthorized: logout,
      });
      setDetail(res);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to load complaint status.");
    } finally {
      setLoading(false);
    }
  }, [session?.accessToken, complaintId, logout]);

  useEffect(() => {
    void loadDetail();
  }, [loadDetail, eventSeq]);

  const submitClarification = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!session?.accessToken || submitting) return;
    setSubmitting(true);
    setError(null);
    setNotice(null);
    try {
      await apiFetch(`/citizen/complaints/${complaintId}/clarify`, {
        method: "POST",
        token: session.accessToken,
        body: { response_text: clarificationText },
        onUnauthorized: logout,
      });
      setClarificationText("");
      setNotice("Clarification submitted to reviewing officers.");
      await loadDetail();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to submit clarification.");
    } finally {
      setSubmitting(false);
    }
  };

  const confirmResolution = async () => {
    if (!session?.accessToken || submitting) return;
    setSubmitting(true);
    setError(null);
    setNotice(null);
    try {
      await apiFetch(`/citizen/complaints/${complaintId}/resolution/confirm`, {
        method: "POST",
        token: session.accessToken,
        onUnauthorized: logout,
      });
      setNotice("Resolution confirmation recorded.");
      await loadDetail();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to confirm resolution.");
    } finally {
      setSubmitting(false);
    }
  };

  const disputeResolution = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!session?.accessToken || submitting) return;
    setSubmitting(true);
    setError(null);
    setNotice(null);
    try {
      await apiFetch(`/citizen/complaints/${complaintId}/resolution/dispute`, {
        method: "POST",
        token: session.accessToken,
        body: { reason: disputeReason },
        onUnauthorized: logout,
      });
      setDisputeReason("");
      setNotice("Dispute submitted and grievance reopened for human review.");
      await loadDetail();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to reopen grievance.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AppShell
      allowedRoles={["student"]}
      title={`Grievance ${complaintId}`}
      subtitle="Track live status updates, answer officer questions, and confirm or dispute proposed resolutions."
    >
      {error && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded-lg bg-emerald-50 border border-emerald-200 px-4 py-3 text-sm text-emerald-800">
          {notice}
        </div>
      )}

      {loading || !detail ? (
        <div className="bg-white rounded-xl border border-slate-200 p-8 text-center text-sm text-slate-500">
          Loading complaint timeline...
        </div>
      ) : (
        <div className="space-y-6">
          <section className="bg-white rounded-xl border border-slate-200 p-6 shadow-sm space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <StatusBadge value={detail.status} />
              <span className="text-xs text-slate-500">
                Channel: <strong className="capitalize">{detail.originating_channel}</strong> &bull;
                Language: <strong className="uppercase">{detail.language}</strong>
              </span>
            </div>
            <div className="text-sm font-bold text-slate-900">
              {detail.category_label} &bull; {detail.location}
            </div>
            <p className="text-sm text-slate-700 whitespace-pre-wrap">{detail.description}</p>
          </section>

          {detail.status === "clarification_requested" && (
            <form
              onSubmit={submitClarification}
              className="bg-white rounded-xl border border-violet-200 p-6 shadow-sm space-y-3"
            >
              <h2 className="text-sm font-bold text-violet-950">
                Respond to Officer Clarification Request
              </h2>
              <textarea
                rows={3}
                required
                value={clarificationText}
                onChange={(e) => setClarificationText(e.target.value)}
                placeholder="Provide the additional details requested..."
                className="w-full rounded-lg border border-slate-300 p-3 text-sm"
              />
              <button
                type="submit"
                disabled={submitting}
                className="px-4 py-2 rounded-lg bg-violet-700 text-white text-sm font-semibold cursor-pointer disabled:opacity-50"
              >
                Submit Clarification
              </button>
            </form>
          )}

          {(detail.status === "resolution_proposed" || detail.status === "resolved") && (
            <section className="bg-white rounded-xl border border-indigo-200 p-6 shadow-sm space-y-4">
              <div>
                <h2 className="text-sm font-bold text-indigo-950">Proposed Resolution</h2>
                <p className="text-sm text-slate-700 mt-1">
                  {detail.resolution_summary || "Resolution recorded by officer."}
                </p>
              </div>

              {detail.status === "resolution_proposed" && (
                <button
                  type="button"
                  disabled={submitting}
                  onClick={() => void confirmResolution()}
                  className="px-4 py-2 rounded-lg bg-emerald-700 text-white text-sm font-semibold cursor-pointer disabled:opacity-50"
                >
                  Confirm Issue Resolved
                </button>
              )}

              <form onSubmit={disputeResolution} className="pt-3 border-t border-slate-200 space-y-2">
                <label className="block text-xs font-semibold text-rose-900" htmlFor="disputeReason">
                  Issue not resolved? Dispute and reopen grievance:
                </label>
                <textarea
                  id="disputeReason"
                  rows={2}
                  required
                  minLength={5}
                  value={disputeReason}
                  onChange={(e) => setDisputeReason(e.target.value)}
                  placeholder="Explain why the issue remains unresolved..."
                  className="w-full rounded-lg border border-rose-200 p-2.5 text-sm"
                />
                <button
                  type="submit"
                  disabled={submitting}
                  className="px-4 py-2 rounded-lg bg-rose-700 text-white text-sm font-semibold cursor-pointer disabled:opacity-50"
                >
                  Dispute Resolution &amp; Reopen
                </button>
              </form>
            </section>
          )}

          <section className="bg-white rounded-xl border border-slate-200 p-6 shadow-sm space-y-3">
            <h2 className="text-sm font-bold text-slate-900">Permitted Status Updates</h2>
            {detail.updates.length === 0 ? (
              <p className="text-xs text-slate-500">
                Your grievance is queued for review. Authorized updates will appear here.
              </p>
            ) : (
              <ul className="space-y-2.5 text-xs">
                {detail.updates.map((u) => (
                  <li key={u.id} className="p-3 rounded-lg bg-slate-50 border border-slate-100">
                    <div className="flex justify-between font-semibold text-slate-800">
                      <span className="capitalize">{u.entry_type.replace(/_/g, " ")}</span>
                      <span className="text-slate-400">
                        {new Date(u.created_at).toLocaleString()}
                      </span>
                    </div>
                    <p className="mt-1 text-slate-700">{u.body}</p>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      )}
    </AppShell>
  );
}
