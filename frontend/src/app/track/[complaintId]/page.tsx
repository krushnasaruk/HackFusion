"use client";

import React, { useCallback, useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { AppShell } from "@/components/AppShell";
import { Progress } from "@/components/Progress";
import { Field, ListSkeleton, Notice, SectionTitle } from "@/components/ui";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import {
  CHANNEL_LABEL,
  LANGUAGE_LABEL,
  UPDATE_LABEL,
  citizenConfirmed,
  citizenProgress,
  formatDate,
  formatDateTime,
  humanize,
  shortCategory,
} from "@/lib/format";
import { CitizenComplaintDetail, CitizenComplaintSummary } from "@/lib/types";

const MY_UPDATE_LABEL: Record<string, string> = {
  ...UPDATE_LABEL,
  clarification_response: "Your answer",
  resolution_dispute: "You said it is not fixed",
};

export default function CitizenComplaintDetailPage() {
  const params = useParams<{ complaintId: string }>();
  const complaintId = String(params.complaintId || "");
  const { session, logout, eventSeq } = useAuth();

  const [detail, setDetail] = useState<CitizenComplaintDetail | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [clarificationText, setClarificationText] = useState("");
  const [disputeReason, setDisputeReason] = useState("");
  const [disputing, setDisputing] = useState(false);

  const loadDetail = useCallback(async () => {
    if (!session?.accessToken || !complaintId) return;
    try {
      const res = await apiFetch<CitizenComplaintDetail>(`/citizen/complaints/${complaintId}`, {
        token: session.accessToken,
        onUnauthorized: logout,
      });
      setDetail(res);
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "We could not load this complaint. Please try again.");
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
      setNotice("Your answer was sent to the officer.");
      await loadDetail();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Your answer was not sent. Please try again.");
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
      const res = await apiFetch<CitizenComplaintSummary>(`/citizen/complaints/${complaintId}/resolution/confirm`, {
        method: "POST",
        token: session.accessToken,
        onUnauthorized: logout,
      });
      setNotice(
        res.status === "resolved"
          ? "Thank you. This complaint is now closed as fixed."
          : "Thank you. Your answer is saved.",
      );
      await loadDetail();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Your reply was not saved. Please try again.");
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
      setDisputing(false);
      setNotice("Your complaint is open again. An officer will look at it.");
      await loadDetail();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Your reply was not saved. Please try again.");
    } finally {
      setSubmitting(false);
    }
  };

  const shownStatus = detail && citizenConfirmed(detail) ? "fix_confirmed" : (detail?.status ?? "");
  const question = detail?.updates.findLast((u) => u.entry_type === "clarification_request");

  const disputeForm = (
    <form onSubmit={disputeResolution} className="mt-6 max-w-[680px]">
      <Field id="disputeReason" label="What is still wrong?" hint="An officer reads this and looks again.">
        <textarea
          id="disputeReason"
          rows={3}
          required
          minLength={5}
          autoFocus
          value={disputeReason}
          onChange={(e) => setDisputeReason(e.target.value)}
          className="input"
        />
      </Field>
      <div className="mt-4 flex flex-wrap gap-3">
        <button type="submit" disabled={submitting} className="btn btn-primary">
          {submitting ? "Sending" : "Send and reopen"}
        </button>
        <button
          type="button"
          disabled={submitting}
          onClick={() => setDisputing(false)}
          className="btn text-link cursor-pointer"
        >
          Cancel
        </button>
      </div>
    </form>
  );

  return (
    <AppShell
      allowedRoles={["student"]}
      back={{ href: "/track", label: "My complaints" }}
      title={detail ? shortCategory(detail.category_label) : "Your complaint"}
      subtitle={
        <span className="tabular-nums">
          {complaintId}
          {detail && `, sent ${formatDate(detail.created_at)}`}
        </span>
      }
      lead={
        detail && (
          <div className="max-w-[900px]">
            <Progress status={shownStatus} />
            <p className="mt-4 text-[18px] leading-7">{citizenProgress(shownStatus).next}</p>
          </div>
        )
      }
    >
      {error && (
        <Notice tone="error" onRetry={detail ? undefined : () => void loadDetail()}>
          {error}
        </Notice>
      )}
      {notice && <Notice tone="success">{notice}</Notice>}

      {!detail ? (
        !error && <ListSkeleton label="Loading your complaint" />
      ) : (
        <>
          {detail.status === "clarification_requested" && (
            <section className="rounded-[4px] bg-brand-pale p-6 md:p-9">
              <h2 className="text-[28px] leading-9 font-bold tracking-tight">
                The officer has a question
              </h2>
              {question && (
                <p className="mt-3 max-w-[65ch] text-[20px] leading-8 whitespace-pre-wrap">
                  {question.body}
                </p>
              )}
              <form onSubmit={submitClarification} className="mt-6 max-w-[680px]">
                <Field id="answer" label="Your answer">
                  <textarea
                    id="answer"
                    rows={3}
                    required
                    minLength={2}
                    value={clarificationText}
                    onChange={(e) => setClarificationText(e.target.value)}
                    className="input"
                  />
                </Field>
                <button type="submit" disabled={submitting} className="btn btn-primary mt-4">
                  {submitting ? "Sending" : "Send answer"}
                </button>
              </form>
            </section>
          )}

          {detail.status === "resolution_proposed" && (
            <section className="rounded-[4px] bg-brand-pale p-6 md:p-9">
              <h2 className="text-[28px] leading-9 font-bold tracking-tight">Is it really fixed?</h2>
              <p className="mt-3 max-w-[65ch] text-[20px] leading-8 whitespace-pre-wrap">
                {detail.resolution_summary || "The officer says the problem is fixed."}
              </p>
              {disputing ? (
                disputeForm
              ) : (
                <div className="mt-6 grid max-w-[680px] gap-3 sm:grid-cols-2">
                  <button
                    type="button"
                    disabled={submitting}
                    onClick={() => void confirmResolution()}
                    className="btn btn-primary min-h-[56px]"
                  >
                    Yes, it is fixed
                  </button>
                  <button
                    type="button"
                    disabled={submitting}
                    onClick={() => setDisputing(true)}
                    className="btn btn-nav min-h-[56px]"
                  >
                    No, it is not fixed
                  </button>
                </div>
              )}
            </section>
          )}

          <div className="grid gap-x-20 gap-y-12 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
            <section>
              <SectionTitle>What has happened</SectionTitle>
              {detail.updates.length === 0 ? (
                <p className="mt-4 max-w-[60ch] text-[18px] leading-7 text-iron">
                  Your complaint is waiting for an officer to read it. Their questions and the fix
                  will appear here.
                </p>
              ) : (
                <ol className="mt-5 border-l-2 border-brand-200">
                  {detail.updates.map((u) => (
                    <li key={u.id} className="pb-7 pl-6 last:pb-0">
                      <h3 className="text-[18px] font-semibold">
                        {MY_UPDATE_LABEL[u.entry_type] ?? humanize(u.entry_type)}
                      </h3>
                      <p className="text-[15px] text-iron">{formatDateTime(u.created_at)}</p>
                      <p className="mt-2 max-w-[65ch] text-[17px] leading-7 whitespace-pre-wrap">
                        {u.body}
                      </p>
                    </li>
                  ))}
                </ol>
              )}

              {detail.status === "resolved" && (
                <div className="mt-10 border-t border-brand-200 pt-6">
                  <h3 className="text-[20px] font-bold">Has the problem come back?</h3>
                  {disputing ? (
                    disputeForm
                  ) : (
                    <button
                      type="button"
                      onClick={() => setDisputing(true)}
                      className="btn btn-ghost mt-4"
                    >
                      No, it is not fixed
                    </button>
                  )}
                </div>
              )}
            </section>

            <section>
              <SectionTitle>What you told us</SectionTitle>
              <p className="mt-4 text-[18px] leading-7 whitespace-pre-wrap">{detail.description}</p>
              <dl className="mt-6 space-y-4 text-[17px]">
                {(
                  [
                    ["Place", detail.location],
                    ["Urgency", humanize(detail.urgency)],
                    ["Sent from", CHANNEL_LABEL[detail.originating_channel]],
                    ["Language", LANGUAGE_LABEL[detail.language]],
                  ] as const
                ).map(([term, value]) => (
                  <div key={term}>
                    <dt className="text-[15px] text-iron">{term}</dt>
                    <dd className="font-semibold first-letter:uppercase">{value}</dd>
                  </div>
                ))}
              </dl>
            </section>
          </div>
        </>
      )}
    </AppShell>
  );
}
