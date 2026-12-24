"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { AppShell } from "@/components/AppShell";
import { RiskBadge, StatusBadge } from "@/components/StatusBadge";
import { MasterSelect } from "@/components/MasterSelect";
import { Disclosure, Facts, Field, ListSkeleton, Notice, SectionTitle } from "@/components/ui";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import {
  CHANNEL_LABEL,
  LANGUAGE_LABEL,
  UPDATE_LABEL,
  citizenConfirmed,
  formatDateTime,
  hoursLeft,
  humanize,
  plural,
  policyReason,
  timeLeft,
} from "@/lib/format";
import { useMasterLists } from "@/lib/masterLists";
import { ComplaintStatus, StaffComplaintDetail } from "@/lib/types";

const FINISHED: ComplaintStatus[] = ["resolved", "closed", "rejected"];
const WAITING: Partial<Record<ComplaintStatus, string>> = {
  clarification_requested: "Your question was sent. The case moves on when the citizen answers.",
  awaiting_citizen_clarification:
    "Your question was sent. The case moves on when the citizen answers.",
  resolution_proposed:
    "The citizen now says if it is really fixed. The case closes only after they confirm.",
};

export default function ComplaintDetailWorkspacePage() {
  const params = useParams<{ complaintId: string }>();
  const complaintId = String(params.complaintId || "");
  const { session, logout, eventSeq } = useAuth();

  const [detail, setDetail] = useState<StaffComplaintDetail | null>(null);
  const { departments, departmentName, categoryName } = useMasterLists();
  const messageRef = useRef<HTMLDivElement>(null);
  const prefilled = useRef(false);
  const [submitting, setSubmitting] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [deptInput, setDeptInput] = useState("");
  const [officerInput, setOfficerInput] = useState("");
  const [statusInput, setStatusInput] = useState<ComplaintStatus>("under_review");
  const [statusReason, setStatusReason] = useState("");
  const [noteInput, setNoteInput] = useState("");
  const [clarificationInput, setClarificationInput] = useState("");
  const [resolutionInput, setResolutionInput] = useState("");
  const [resolutionEvidence, setResolutionEvidence] = useState("");
  const [escalationInput, setEscalationInput] = useState("");
  const [incidentTitle, setIncidentTitle] = useState("");
  const [incidentJurisdiction, setIncidentJurisdiction] = useState("Nanded District");

  const loadDetail = useCallback(async () => {
    if (!session?.accessToken || !complaintId) return;
    try {
      const res = await apiFetch<StaffComplaintDetail>(`/staff/complaints/${complaintId}`, {
        token: session.accessToken,
        onUnauthorized: logout,
      });
      setDetail(res);
      // Later refreshes must not overwrite what the officer is typing.
      if (!prefilled.current) {
        prefilled.current = true;
        setDeptInput(
          res.assigned_department_code ||
            res.policy_decisions[0]?.selected_department?.department_code ||
            "",
        );
        setOfficerInput(res.assigned_officer_id || "");
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "We could not load this complaint. Please try again.");
    }
  }, [session?.accessToken, complaintId, logout]);

  useEffect(() => {
    void loadDetail();
  }, [loadDetail, eventSeq]);

  useEffect(() => {
    if (error || feedback) messageRef.current?.scrollIntoView({ block: "nearest" });
  }, [error, feedback]);

  const runAction = async (
    path: string,
    body: unknown,
    successMessage: string,
    clearInputs?: () => void,
  ) => {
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
      clearInputs?.();
      await loadDetail();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "That did not work. Nothing was changed. Please try again.");
    } finally {
      setSubmitting(false);
    }
  };

  const reviewRec = async (recId: string, decision: "approved" | "rejected" | "dismissed") => {
    await runAction(
      `/recommendations/${recId}/review`,
      { decision, review_notes: `Reviewed by ${session?.actorId || "staff"}` },
      `Suggestion ${decision}.`,
    );
  };

  const policy = detail?.policy_decisions[0];
  const finished = detail ? FINISHED.includes(detail.status) : false;
  const confirmed = detail ? citizenConfirmed(detail) : false;
  const prediction = detail?.sla_prediction;
  const suggestedDepartment = policy?.selected_department?.department_code;

  return (
    <AppShell
      allowedRoles={["officer", "supervisor", "admin"]}
      back={{ href: "/dashboard/complaints", label: "All complaints" }}
      title={detail ? categoryName(detail.category_code, detail.category_label) : "Complaint"}
      subtitle={detail?.location}
      lead={
        detail && (
          <Facts
            items={[
              ["Number", <span key="n" className="tabular-nums">{detail.complaint_id}</span>],
              ["Status", <StatusBadge key="s" value={detail.status} />],
              [
                "Target",
                finished
                  ? "Finished"
                  : policy?.sla_days
                    ? timeLeft(hoursLeft(detail.created_at, policy.sla_days))
                    : "No target set",
              ],
              [
                "Department",
                detail.assigned_department_code
                  ? departmentName(detail.assigned_department_code)
                  : suggestedDepartment
                    ? `${departmentName(suggestedDepartment)} (from the rules)`
                    : "None yet",
              ],
              ["Urgency", humanize(detail.urgency)],
              [
                "Citizen",
                policy?.identity_hiding_required
                  ? "Hidden for this category"
                  : detail.masked_reporter_ref,
              ],
            ]}
          />
        )
      }
    >
      {(error || feedback) && (
        <div ref={messageRef} className="scroll-mt-24 space-y-4">
          {error && (
            <Notice tone="error" onRetry={detail ? undefined : () => void loadDetail()}>
              {error}
            </Notice>
          )}
          {feedback && <Notice tone="success">{feedback}</Notice>}
        </div>
      )}

      {!detail ? (
        !error && <ListSkeleton rows={6} label="Loading the complaint" />
      ) : (
        <div className="grid gap-x-16 gap-y-12 lg:grid-cols-[minmax(0,1.65fr)_minmax(0,1fr)]">
          <div className="space-y-12 text-[17px] leading-7">
            <section>
              <SectionTitle>What the citizen wrote</SectionTitle>
              <p className="mt-4 max-w-[65ch] text-[20px] leading-8 whitespace-pre-wrap" lang={detail.language}>
                {detail.description}
              </p>
              <p className="mt-3 text-[16px] text-iron">
                Sent from {CHANNEL_LABEL[detail.originating_channel] ?? detail.originating_channel} in{" "}
                {LANGUAGE_LABEL[detail.language]}, {formatDateTime(detail.created_at)}
              </p>
              {detail.resolution_summary && (
                <div className="mt-6 rounded-[4px] bg-brand-100 p-5">
                  <h3 className="font-semibold">Proposed fix</h3>
                  <p className="mt-1 whitespace-pre-wrap">{detail.resolution_summary}</p>
                </div>
              )}
              {detail.last_dispute_reason && (
                <div className="mt-6 rounded-[4px] border border-danger p-5">
                  <h3 className="font-semibold text-danger">
                    The citizen said it was not fixed ({plural(detail.dispute_count, "time")})
                  </h3>
                  <p className="mt-1 whitespace-pre-wrap">{detail.last_dispute_reason}</p>
                </div>
              )}
            </section>

            <section>
              <SectionTitle>What the rules decided</SectionTitle>
              {!policy ? (
                <p className="mt-3 text-iron">The rules have not checked this complaint yet.</p>
              ) : (
                <>
                  <ul className="mt-4 list-disc space-y-1.5 pl-5">
                    <li>
                      {policy.requires_human_review
                        ? "A person must decide. It cannot be handled automatically."
                        : "The rules do not demand a review by a person."}
                    </li>
                    {policy.sensitive && <li>Confidential type. The citizen&apos;s identity is protected.</li>}
                    {suggestedDepartment && <li>It belongs to: {departmentName(suggestedDepartment)}.</li>}
                    {policy.sla_days && <li>Target time: {plural(policy.sla_days, "day")}.</li>}
                  </ul>
                  <div className="mt-4 border-y border-brand-100">
                    <Disclosure title="All reasons">
                      <ul className="list-disc space-y-1.5 pl-5 text-[16px] leading-6 text-iron">
                        {policy.decision_reasons.map((reason) => (
                          <li key={reason}>{policyReason(reason)}</li>
                        ))}
                      </ul>
                      <p className="mt-3 text-[15px] text-iron">Rules version {policy.policy_version}</p>
                    </Disclosure>
                  </div>
                  <h3 className="mt-6 font-semibold">AI confidence</h3>
                  <p className="text-iron">
                    {policy.confidence_input === null
                      ? "Not recorded for this complaint."
                      : `The AI was ${Math.round(policy.confidence_input * 100)}% sure of the type.`}{" "}
                    Below {Math.round(policy.confidence_threshold * 100)}%, a person must check it.
                  </p>
                </>
              )}
            </section>

            {detail.recommendations.length > 0 && (
              <section>
                <SectionTitle>AI suggestions</SectionTitle>
                <ul className="mt-2 divide-y divide-brand-100">
                  {detail.recommendations.map((rec) => (
                    <li key={rec.recommendation_id} className="py-5">
                      <h3 className="text-[18px] font-semibold">{rec.title}</h3>
                      <p className="mt-1 text-iron">{rec.reason}</p>
                      {rec.status === "pending_review" ? (
                        <div className="mt-3 flex flex-wrap gap-3">
                          <button
                            type="button"
                            disabled={submitting}
                            onClick={() => void reviewRec(rec.recommendation_id, "approved")}
                            className="btn btn-primary"
                          >
                            Approve
                          </button>
                          <button
                            type="button"
                            disabled={submitting}
                            onClick={() => void reviewRec(rec.recommendation_id, "dismissed")}
                            className="btn btn-ghost"
                          >
                            Dismiss
                          </button>
                        </div>
                      ) : (
                        <p className="mt-1 font-semibold">{humanize(rec.status)}</p>
                      )}
                    </li>
                  ))}
                </ul>
              </section>
            )}

            <section>
              <SectionTitle>Similar past cases</SectionTitle>
              {!detail.historical_evidence || detail.historical_evidence.results.length === 0 ? (
                <p className="mt-3 text-iron">No past case is close enough to compare.</p>
              ) : (
                <ul className="mt-2 divide-y divide-brand-100">
                  {detail.historical_evidence.results.slice(0, 3).map((hit) => (
                    <li key={hit.historical_case_id} className="py-4">
                      <h3 className="font-semibold">
                        {hit.historical_case_id}, {humanize(hit.resolution_status).toLowerCase()},{" "}
                        {Math.round((hit.combined_score ?? hit.similarity_score ?? 0) * 100)}% alike
                      </h3>
                      <p className="mt-0.5 text-iron">{hit.sanitized_excerpt || hit.summary}</p>
                      {hit.resolution_summary && (
                        <p className="mt-0.5">What was done: {hit.resolution_summary}</p>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </section>

            <section>
              <SectionTitle>Possible duplicates</SectionTitle>
              {detail.incidents.length > 0 && (
                <p className="mt-3">
                  Part of incident <strong>{detail.incidents[0].incident_reference}</strong> with{" "}
                  {plural(detail.incidents[0].complaint_count, "complaint")}.{" "}
                  <Link href="/dashboard/incidents" className="text-link font-medium">
                    See incidents
                  </Link>
                </p>
              )}
              {detail.related_candidates && detail.related_candidates.candidates.length > 0 ? (
                <ul className="mt-2 divide-y divide-brand-100">
                  {detail.related_candidates.candidates.slice(0, 4).map((cand) => (
                    <li key={cand.id} className="py-4">
                      <Link
                        href={`/dashboard/complaints/${cand.candidate_complaint_id}`}
                        className="text-link font-semibold tabular-nums"
                      >
                        {cand.candidate_complaint_id}
                      </Link>{" "}
                      {Math.round(cand.candidate_score * 100)}% alike
                      <p className="mt-0.5 text-iron">{cand.explanation}</p>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="mt-3 text-iron">No other complaint looks like this one.</p>
              )}
            </section>

            <section>
              <SectionTitle>Messages and notes</SectionTitle>
              {detail.communications.length === 0 ? (
                <p className="mt-3 text-iron">Nothing has been written yet.</p>
              ) : (
                <ol className="mt-5 border-l-2 border-brand-200">
                  {detail.communications.map((c) => (
                    <li key={c.id} className="pb-7 pl-6 last:pb-0">
                      <h3 className="font-semibold">{UPDATE_LABEL[c.entry_type] ?? humanize(c.entry_type)}</h3>
                      <p className="text-[15px] leading-6 text-iron">
                        {c.author_actor_id}, {formatDateTime(c.created_at)}
                      </p>
                      <p className="mt-1.5 max-w-[65ch] whitespace-pre-wrap">{c.body}</p>
                    </li>
                  ))}
                </ol>
              )}
              <div className="mt-6 border-y border-brand-100">
                <Disclosure title={`Full history (${detail.audit_entries.length})`}>
                  <ol className="space-y-3 text-[16px] leading-6">
                    {detail.audit_entries.map((a) => (
                      <li key={a.audit_id}>
                        <span className="font-semibold">{humanize(a.action)}</span>
                        <span className="text-iron">
                          , {a.actor_id.replace(/^system:/, "")}, {formatDateTime(a.timestamp)}
                        </span>
                        {a.reason && (
                          <p className="text-iron">
                            {a.reason.split("; ").map(policyReason).join(" ")}
                          </p>
                        )}
                      </li>
                    ))}
                  </ol>
                </Disclosure>
              </div>
            </section>
          </div>

          <div className="space-y-10">
            <section className="rounded-[4px] bg-brand-ink p-6 text-white md:p-7">
              <h2 className="text-[26px] leading-8 font-bold tracking-tight">
                {finished
                  ? "Finished"
                  : confirmed
                    ? "The citizen says it is fixed"
                    : WAITING[detail.status]
                      ? "Waiting for the citizen"
                      : "Next"}
              </h2>
              {finished ? (
                <p className="mt-2 text-[17px] leading-7">
                  Nothing to do. It opens again if the citizen says the problem is back.
                </p>
              ) : confirmed && session?.role === "officer" ? (
                <p className="mt-2 text-[17px] leading-7">A supervisor checks it once more and closes the case.</p>
              ) : confirmed ? (
                <>
                  <p className="mt-2 text-[17px] leading-7">Check it once more, then close the case.</p>
                  <button
                    type="button"
                    disabled={submitting}
                    onClick={() =>
                      void runAction(
                        `/complaints/${complaintId}/status`,
                        { status: "resolved", reason: "Closed after the citizen confirmed the fix." },
                        "The case is closed as resolved.",
                      )
                    }
                    className="btn mt-5 w-full cursor-pointer rounded-[4px] bg-white text-brand-ink hover:bg-brand-pale focus-visible:outline-white"
                  >
                    {submitting ? "Saving" : "Close as resolved"}
                  </button>
                </>
              ) : WAITING[detail.status] ? (
                <p className="mt-2 text-[17px] leading-7">{WAITING[detail.status]}</p>
              ) : ["submitted", "awaiting_review", "reopened"].includes(detail.status) ? (
                <>
                  <p className="mt-2 text-[17px] leading-7">
                    Read the complaint and the rules. Then take the case and start work.
                  </p>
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
                        "You took the case. It is now under review.",
                      )
                    }
                    className="btn mt-5 w-full cursor-pointer rounded-[4px] bg-white text-brand-ink hover:bg-brand-pale focus-visible:outline-white"
                  >
                    {submitting ? "Saving" : "Take this case"}
                  </button>
                </>
              ) : (
                <form
                  className="mt-2"
                  onSubmit={(e) => {
                    e.preventDefault();
                    const proof = resolutionEvidence.trim();
                    void runAction(
                      `/complaints/${complaintId}/propose-resolution`,
                      {
                        resolution_summary: proof
                          ? `${resolutionInput.trim()}\nProof: ${proof}`
                          : resolutionInput.trim(),
                      },
                      "The fix was sent to the citizen to confirm or reject.",
                      () => {
                        setResolutionInput("");
                        setResolutionEvidence("");
                      },
                    );
                  }}
                >
                  <p className="text-[17px] leading-7">
                    When the work is done, tell the citizen what you fixed. They confirm it.
                  </p>
                  <label htmlFor="fix" className="mt-5 mb-1.5 block font-semibold">
                    What was fixed
                  </label>
                  <textarea
                    id="fix"
                    rows={4}
                    required
                    minLength={5}
                    value={resolutionInput}
                    onChange={(e) => setResolutionInput(e.target.value)}
                    className="input focus-visible:outline-white"
                  />
                  <label htmlFor="proof" className="mt-4 mb-1.5 block font-semibold">
                    Proof or work order number (optional)
                  </label>
                  <input
                    id="proof"
                    type="text"
                    value={resolutionEvidence}
                    onChange={(e) => setResolutionEvidence(e.target.value)}
                    className="input focus-visible:outline-white"
                  />
                  <button
                    type="submit"
                    disabled={submitting}
                    className="btn mt-5 w-full cursor-pointer rounded-[4px] bg-white text-brand-ink hover:bg-brand-pale focus-visible:outline-white"
                  >
                    {submitting ? "Sending" : "Send fix to the citizen"}
                  </button>
                </form>
              )}
            </section>

            <section className="text-[17px] leading-7">
              <SectionTitle>Risk of being late</SectionTitle>
              {!prediction ? (
                <p className="mt-3 text-iron">No estimate for this complaint.</p>
              ) : (
                <>
                  <p className="mt-3 text-[20px] font-semibold">
                    <RiskBadge value={prediction.risk_level} />
                    {prediction.sla_breach_probability !== null &&
                      `, ${Math.round(prediction.sla_breach_probability * 100)}% chance`}
                  </p>
                  <p className="mt-1 text-iron">
                    {prediction.prediction_status === "completed"
                      ? `Cases like this took about ${prediction.predicted_resolution_days?.toFixed(1)} days.`
                      : prediction.insufficient_data_reason || "There is not enough data to estimate."}
                  </p>
                  {prediction.contributing_factors.length > 0 && (
                    <>
                      <h3 className="mt-4 font-semibold">Why</h3>
                      <ul className="mt-1 list-disc space-y-1 pl-5 text-[16px] leading-6 text-iron">
                        {prediction.contributing_factors.map((factor) => (
                          <li key={factor}>{factor}</li>
                        ))}
                      </ul>
                    </>
                  )}
                  {prediction.is_experimental && (
                    <p className="mt-3 text-[15px] leading-6 text-iron">
                      Experimental estimate from synthetic past cases.
                    </p>
                  )}
                </>
              )}
            </section>

            <section>
              <SectionTitle>Other actions</SectionTitle>
              <div className="mt-3 divide-y divide-brand-200 border-y border-brand-200">
                <Disclosure title="Assign to a department" group="actions">
                  <form
                    className="space-y-4"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void runAction(
                        `/complaints/${complaintId}/assign`,
                        { department_code: deptInput, officer_id: officerInput.trim() || null },
                        "The complaint was assigned.",
                      );
                    }}
                  >
                    <Field id="dept" label="Department">
                      <MasterSelect
                        id="dept"
                        required
                        empty="Choose a department"
                        options={departments.map((d) => [d.department_code, d.department_name])}
                        value={deptInput}
                        onChange={setDeptInput}
                      />
                    </Field>
                    <Field id="officer" label="Officer ID (optional)">
                      <input
                        id="officer"
                        type="text"
                        value={officerInput}
                        onChange={(e) => setOfficerInput(e.target.value)}
                        className="input"
                      />
                    </Field>
                    <button type="submit" disabled={submitting} className="btn btn-primary">
                      Assign
                    </button>
                  </form>
                </Disclosure>

                <Disclosure title="Ask the citizen a question" group="actions">
                  <form
                    className="space-y-4"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void runAction(
                        `/complaints/${complaintId}/request-clarification`,
                        { question: clarificationInput.trim() },
                        "Your question was sent to the citizen.",
                        () => setClarificationInput(""),
                      );
                    }}
                  >
                    <Field id="question" label="Your question" hint="The citizen reads this.">
                      <textarea
                        id="question"
                        rows={3}
                        required
                        minLength={5}
                        value={clarificationInput}
                        onChange={(e) => setClarificationInput(e.target.value)}
                        className="input"
                      />
                    </Field>
                    <button type="submit" disabled={submitting} className="btn btn-primary">
                      Send question
                    </button>
                  </form>
                </Disclosure>

                <Disclosure title="Add a staff note" group="actions">
                  <form
                    className="space-y-4"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void runAction(
                        `/complaints/${complaintId}/notes`,
                        { body: noteInput.trim() },
                        "Your note was saved.",
                        () => setNoteInput(""),
                      );
                    }}
                  >
                    <Field id="note" label="Note" hint="Only staff can read this.">
                      <textarea
                        id="note"
                        rows={3}
                        required
                        minLength={3}
                        value={noteInput}
                        onChange={(e) => setNoteInput(e.target.value)}
                        className="input"
                      />
                    </Field>
                    <button type="submit" disabled={submitting} className="btn btn-primary">
                      Save note
                    </button>
                  </form>
                </Disclosure>

                <Disclosure title="Group as an incident" group="actions">
                  <form
                    className="space-y-4"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void runAction(
                        "/incidents",
                        {
                          title: incidentTitle.trim(),
                          category_code: detail.category_code,
                          jurisdiction: incidentJurisdiction.trim(),
                          locality: detail.location,
                          initial_complaint_id: detail.complaint_id,
                          linking_reason: "Officer grouped incident from detail console.",
                        },
                        "A new incident was made with this complaint in it.",
                        () => setIncidentTitle(""),
                      );
                    }}
                  >
                    <Field
                      id="incidentTitle"
                      label="Incident name"
                      hint="For example: Water leak, Shivaji Nagar"
                    >
                      <input
                        id="incidentTitle"
                        type="text"
                        required
                        minLength={5}
                        value={incidentTitle}
                        onChange={(e) => setIncidentTitle(e.target.value)}
                        className="input"
                      />
                    </Field>
                    <Field id="incidentArea" label="Area">
                      <input
                        id="incidentArea"
                        type="text"
                        required
                        value={incidentJurisdiction}
                        onChange={(e) => setIncidentJurisdiction(e.target.value)}
                        className="input"
                      />
                    </Field>
                    <button type="submit" disabled={submitting} className="btn btn-primary">
                      Make incident
                    </button>
                  </form>
                </Disclosure>

                <Disclosure title="Change status" group="actions">
                  <form
                    className="space-y-4"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void runAction(
                        `/complaints/${complaintId}/status`,
                        { status: statusInput, reason: statusReason.trim() },
                        "The status was changed.",
                        () => setStatusReason(""),
                      );
                    }}
                  >
                    <Field
                      id="newStatus"
                      label="New status"
                      hint="Confidential cases need a supervisor to mark them resolved."
                    >
                      <select
                        id="newStatus"
                        value={statusInput}
                        onChange={(e) => setStatusInput(e.target.value as ComplaintStatus)}
                        className="input"
                      >
                        <option value="under_review">Under review</option>
                        <option value="resolved">Resolved</option>
                        <option value="reopened">Reopened</option>
                        <option value="closed">Closed</option>
                      </select>
                    </Field>
                    <Field id="reason" label="Reason">
                      <input
                        id="reason"
                        type="text"
                        required
                        minLength={3}
                        value={statusReason}
                        onChange={(e) => setStatusReason(e.target.value)}
                        className="input"
                      />
                    </Field>
                    <button type="submit" disabled={submitting} className="btn btn-primary">
                      Change status
                    </button>
                  </form>
                </Disclosure>

                <Disclosure title="Escalate to a supervisor" group="actions">
                  <form
                    className="space-y-4"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void runAction(
                        `/complaints/${complaintId}/escalate`,
                        { reason: escalationInput.trim() },
                        "The complaint was sent to a supervisor.",
                        () => setEscalationInput(""),
                      );
                    }}
                  >
                    <Field id="escalation" label="Why does a supervisor need to see it?">
                      <textarea
                        id="escalation"
                        rows={3}
                        required
                        minLength={5}
                        value={escalationInput}
                        onChange={(e) => setEscalationInput(e.target.value)}
                        className="input"
                      />
                    </Field>
                    <button type="submit" disabled={submitting} className="btn btn-primary">
                      Escalate
                    </button>
                  </form>
                </Disclosure>
              </div>
            </section>
          </div>
        </div>
      )}
    </AppShell>
  );
}
