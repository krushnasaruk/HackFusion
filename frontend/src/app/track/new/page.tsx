"use client";

import React, { useState } from "react";
import Link from "next/link";
import { AppShell } from "@/components/AppShell";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";

const TELEGRAM_CATEGORIES = [
  { code: "academic_classes", label: "Academic & Classes" },
  { code: "facilities_maintenance", label: "Facilities & Maintenance" },
  { code: "hostel_dining", label: "Hostel & Dining" },
  { code: "administration_records", label: "Administration & Records" },
  { code: "other_general", label: "Other / General" },
] as const;

interface AITriageDraftResponse {
  execution_id: string;
  status: string;
  detected_language: string;
  suggested_category: string | null;
  confidence: number | null;
  extracted_location: string | null;
  requires_clarification: boolean;
  clarification_question: string | null;
  requires_human_review: boolean;
  recommended_next_step: string;
}

interface ComplaintCreatedResponse {
  complaint_id: string;
  status: string;
  category_code: string;
  assigned_department_code: string | null;
  human_review_required: boolean;
}

export default function CitizenSubmitGrievancePage() {
  const { session, logout } = useAuth();
  const [language, setLanguage] = useState<"en" | "hi" | "mr">("en");
  const [categoryCode, setCategoryCode] = useState<string>("facilities_maintenance");
  const [urgency, setUrgency] = useState<"low" | "normal" | "high" | "critical">("normal");
  const [location, setLocation] = useState("");
  const [description, setDescription] = useState("");
  const [aiDraft, setAiDraft] = useState<AITriageDraftResponse | null>(null);
  const [reviewStep, setReviewStep] = useState(false);
  const [created, setCreated] = useState<ComplaintCreatedResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const runAiAssist = async () => {
    if (!session?.accessToken || description.trim().length < 10) {
      setError("Please enter at least 10 characters before running AI-assisted drafting.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch<AITriageDraftResponse>("/ai/triage", {
        method: "POST",
        token: session.accessToken,
        onUnauthorized: logout,
        body: JSON.stringify({
          message: description.trim(),
          language_hint: language,
          known_location: location.trim() || null,
        }),
      });
      setAiDraft(res);
      if (res.extracted_location && !location.trim()) {
        setLocation(res.extracted_location);
      }
      if (
        res.suggested_category &&
        TELEGRAM_CATEGORIES.some((c) => c.code === res.suggested_category)
      ) {
        setCategoryCode(res.suggested_category);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "AI drafting helper failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!session?.accessToken) return;
    if (!reviewStep) {
      setReviewStep(true);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch<ComplaintCreatedResponse>("/complaints", {
        method: "POST",
        token: session.accessToken,
        onUnauthorized: logout,
        body: JSON.stringify({
          originating_channel: "web",
          channel_user_ref: session.actorId,
          language,
          category_code: categoryCode,
          description: description.trim(),
          location: location.trim(),
          urgency,
          confirmed_by_submitter: true,
          ai_decision_id: aiDraft?.execution_id ?? null,
        }),
      });
      setCreated(res);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to submit grievance.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <AppShell
      allowedRoles={["student"]}
      title="Submit a Grievance"
      subtitle="Multilingual web intake routed through the same authoritative HackFusion policy and workflow engine as Telegram."
    >
      {error && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}

      {created ? (
        <div className="bg-white rounded-xl border border-emerald-200 p-6 shadow-sm space-y-4">
          <h2 className="text-lg font-bold text-emerald-900">Grievance Registered</h2>
          <p className="text-sm text-slate-700">
            Complaint Reference:{" "}
            <span className="font-mono font-bold text-slate-900">{created.complaint_id}</span>
          </p>
          <p className="text-xs text-slate-600">
            Status: <span className="font-semibold">{created.status}</span> &bull; Routing:{" "}
            <span className="font-semibold">
              {created.assigned_department_code ?? "Pending Human Review / Unassigned Queue"}
            </span>
          </p>
          <div className="flex gap-3">
            <Link
              href={`/track/${created.complaint_id}`}
              className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-semibold text-white hover:bg-slate-800"
            >
              Track Complaint
            </Link>
            <button
              type="button"
              onClick={() => {
                setCreated(null);
                setReviewStep(false);
                setDescription("");
                setLocation("");
                setAiDraft(null);
              }}
              className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700"
            >
              Submit Another
            </button>
          </div>
        </div>
      ) : (
        <form
          onSubmit={handleSubmit}
          className="bg-white rounded-xl border border-slate-200 p-6 shadow-sm space-y-5 max-w-3xl"
        >
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Language</label>
              <select
                value={language}
                disabled={reviewStep}
                onChange={(e) => setLanguage(e.target.value as "en" | "hi" | "mr")}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              >
                <option value="en">English (EN)</option>
                <option value="hi">Hindi (HI)</option>
                <option value="mr">Marathi (MR)</option>
              </select>
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Category</label>
              <select
                value={categoryCode}
                disabled={reviewStep}
                onChange={(e) => setCategoryCode(e.target.value)}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              >
                {TELEGRAM_CATEGORIES.map((c) => (
                  <option key={c.code} value={c.code}>
                    {c.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-xs font-medium text-slate-700 mb-1">Urgency</label>
              <select
                value={urgency}
                disabled={reviewStep}
                onChange={(e) =>
                  setUrgency(e.target.value as "low" | "normal" | "high" | "critical")
                }
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              >
                <option value="low">Low</option>
                <option value="normal">Normal</option>
                <option value="high">High</option>
                <option value="critical">Critical</option>
              </select>
            </div>
          </div>

          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">Location</label>
            <input
              type="text"
              required
              minLength={2}
              disabled={reviewStep}
              value={location}
              onChange={(e) => setLocation(e.target.value)}
              placeholder="e.g., North Hostel Block B, Ground Floor"
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">
              Grievance Description
            </label>
            <textarea
              rows={4}
              required
              minLength={10}
              disabled={reviewStep}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Describe the issue clearly..."
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
          </div>

          {aiDraft && (
            <div className="rounded-lg bg-sky-50 border border-sky-200 p-3 text-xs text-sky-900 space-y-1">
              <div className="font-semibold">AI Triage Recommendation (Advisory Only)</div>
              <div>
                Suggested Category: <span className="font-mono">{aiDraft.suggested_category ?? "—"}</span>{" "}
                &bull; Human Review: {aiDraft.requires_human_review ? "Required" : "Policy-gated"}
              </div>
              {aiDraft.clarification_question && (
                <div>Clarification note: {aiDraft.clarification_question}</div>
              )}
            </div>
          )}

          {reviewStep && (
            <div className="rounded-lg bg-amber-50 border border-amber-200 p-3 text-xs text-amber-900">
              Please confirm your details above before final submission. Deterministic policy will evaluate routing upon submission.
            </div>
          )}

          <div className="flex flex-wrap gap-3">
            {!reviewStep ? (
              <>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void runAiAssist()}
                  className="rounded-lg border border-sky-300 bg-sky-50 px-4 py-2 text-sm font-medium text-sky-900 hover:bg-sky-100 disabled:opacity-50"
                >
                  AI-Assisted Draft Check
                </button>
                <button
                  type="submit"
                  disabled={busy}
                  className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
                >
                  Review & Confirm
                </button>
              </>
            ) : (
              <>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => setReviewStep(false)}
                  className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700"
                >
                  Edit Details
                </button>
                <button
                  type="submit"
                  disabled={busy}
                  className="rounded-lg bg-emerald-700 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-800 disabled:opacity-50"
                >
                  {busy ? "Submitting..." : "Confirm & Submit Grievance"}
                </button>
              </>
            )}
          </div>
        </form>
      )}
    </AppShell>
  );
}
