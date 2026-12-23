"use client";

import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { AppShell } from "@/components/AppShell";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";

const FALLBACK_CATEGORIES = [
  { code: "academic_support", label: "Academic & Classes" },
  { code: "facilities_maintenance", label: "Facilities & Maintenance" },
  { code: "hostel_dining", label: "Hostel & Dining" },
  { code: "administration_records", label: "Administration & Records" },
  { code: "other_general", label: "Other / General" },
] as const;

interface CategoryOption {
  code: string;
  label: string;
}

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
  location?: { raw_text?: string | null } | null;
  clarification?: { question?: string | null } | null;
  policy_decision?: { requires_human_review?: boolean } | null;
}

interface VoiceTranscribeResponse {
  transcript: string;
  detected_language: string | null;
  provider_name: string;
  is_mock: boolean;
  duration_seconds: number | null;
  triage_draft: AITriageDraftResponse | null;
}

interface ComplaintCreatedResponse {
  complaint_id: string;
  status: string;
  category_code: string;
  category_label: string;
  urgency: string;
  created_at: string;
}

function makeDraftIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `web-${crypto.randomUUID()}`;
  }
  return `web-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

export default function CitizenSubmitGrievancePage() {
  const { session, logout } = useAuth();
  const [language, setLanguage] = useState<"en" | "hi" | "mr">("en");
  const [categories, setCategories] = useState<CategoryOption[]>([...FALLBACK_CATEGORIES]);
  const [categoryCode, setCategoryCode] = useState<string>("facilities_maintenance");
  const [urgency, setUrgency] = useState<"low" | "normal" | "high" | "urgent">("normal");
  const [location, setLocation] = useState("");
  const [description, setDescription] = useState("");
  const [idempotencyKey, setIdempotencyKey] = useState<string>(() => makeDraftIdempotencyKey());
  const [aiDraft, setAiDraft] = useState<AITriageDraftResponse | null>(null);
  const [reviewStep, setReviewStep] = useState(false);
  const [created, setCreated] = useState<ComplaintCreatedResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [voiceBusy, setVoiceBusy] = useState(false);
  const [recording, setRecording] = useState(false);
  const [voiceStatus, setVoiceStatus] = useState<string | null>(null);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const recordedChunksRef = useRef<Blob[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!session?.accessToken) return;
    let active = true;
    void apiFetch<{ items: Array<{ category_code: string; category_name: string }> }>(
      "/categories?limit=50",
      {
        token: session.accessToken,
        onUnauthorized: logout,
      },
    )
      .then((res) => {
        if (!active || !res.items?.length) return;
        const seen = new Set<string>();
        const loaded: CategoryOption[] = [];
        for (const item of res.items) {
          if (!seen.has(item.category_code)) {
            seen.add(item.category_code);
            loaded.push({ code: item.category_code, label: item.category_name });
          }
        }
        if (loaded.length > 0) {
          setCategories(loaded);
          if (!loaded.some((c) => c.code === categoryCode)) {
            setCategoryCode(loaded[0].code);
          }
        }
      })
      .catch(() => {
        // Keep FALLBACK_CATEGORIES if category lookup fails transiently
      });
    return () => {
      active = false;
    };
  }, [session?.accessToken, logout, categoryCode]);

  const transcribeAudioBlob = async (blob: Blob, filename: string) => {
    if (!session?.accessToken) return;
    setVoiceBusy(true);
    setError(null);
    setVoiceStatus("Transcribing audio...");
    try {
      const form = new FormData();
      form.append("audio_file", blob, filename);
      form.append("language_hint", language);
      const res = await apiFetch<VoiceTranscribeResponse>("/ai/transcribe", {
        method: "POST",
        token: session.accessToken,
        onUnauthorized: logout,
        body: form,
      });
      setDescription(res.transcript);
      setVoiceStatus(
        res.is_mock
          ? `Transcribed via ${res.provider_name} (synthetic/mock mode) — please review & edit below before confirming.`
          : `Transcribed via ${res.provider_name} — please review & edit below before confirming.`,
      );
      if (res.triage_draft) {
        setAiDraft(res.triage_draft);
        const loc =
          res.triage_draft.extracted_location ??
          res.triage_draft.location?.raw_text ??
          null;
        if (loc && !location.trim()) {
          setLocation(loc);
        }
        if (
          res.triage_draft.suggested_category &&
          categories.some((c) => c.code === res.triage_draft?.suggested_category)
        ) {
          setCategoryCode(res.triage_draft.suggested_category);
        }
      }
    } catch (err) {
      setVoiceStatus(null);
      setError(err instanceof ApiError ? err.message : "Audio transcription failed.");
    } finally {
      setVoiceBusy(false);
    }
  };

  const handleAudioFileSelected = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    await transcribeAudioBlob(file, file.name);
    e.target.value = "";
  };

  const toggleRecording = async () => {
    if (recording && mediaRecorderRef.current) {
      mediaRecorderRef.current.stop();
      setRecording(false);
      return;
    }
    if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      setError("Browser microphone recording is unavailable here. Please upload an audio file instead.");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const recorder = new MediaRecorder(stream);
      recordedChunksRef.current = [];
      recorder.ondataavailable = (ev) => {
        if (ev.data.size > 0) recordedChunksRef.current.push(ev.data);
      };
      recorder.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        const audioBlob = new Blob(recordedChunksRef.current, { type: "audio/webm" });
        void transcribeAudioBlob(audioBlob, "recording.webm");
      };
      mediaRecorderRef.current = recorder;
      recorder.start();
      setRecording(true);
      setVoiceStatus("Recording voice complaint... Click Stop when finished.");
    } catch {
      setError("Microphone permission denied or unavailable. Please upload an audio file instead.");
    }
  };

  const runAiAssist = async () => {
    if (!session?.accessToken || busy || description.trim().length < 10) {
      if (description.trim().length < 10) {
        setError("Please enter at least 10 characters before running AI-assisted drafting.");
      }
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const res = await apiFetch<AITriageDraftResponse>("/ai/triage", {
        method: "POST",
        token: session.accessToken,
        onUnauthorized: logout,
        body: {
          message: description.trim(),
          language_hint: language,
          known_location: location.trim() || null,
        },
      });
      setAiDraft(res);
      if (res.extracted_location && !location.trim()) {
        setLocation(res.extracted_location);
      }
      if (
        res.suggested_category &&
        categories.some((c) => c.code === res.suggested_category)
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
    if (!session?.accessToken || busy) return;
    if (location.trim().length < 2) {
      setError("Please enter a valid location (at least 2 characters).");
      return;
    }
    if (description.trim().length < 10) {
      setError("Please enter a detailed grievance description (at least 10 characters).");
      return;
    }
    if (!reviewStep) {
      setError(null);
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
        body: {
          originating_channel: "web",
          channel_user_ref: session.actorId,
          language,
          category_code: categoryCode,
          description: description.trim(),
          location: location.trim(),
          urgency,
          confirmed_by_submitter: true,
          idempotency_key: idempotencyKey,
          ai_decision_id: aiDraft?.execution_id ?? null,
        },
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
            Status: <span className="font-semibold">{created.status}</span> &bull; Category:{" "}
            <span className="font-semibold">{created.category_label}</span> &bull; Urgency:{" "}
            <span className="font-semibold">{created.urgency}</span>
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
                setIdempotencyKey(makeDraftIdempotencyKey());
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
                {categories.map((c) => (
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
                  setUrgency(e.target.value as "low" | "normal" | "high" | "urgent")
                }
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              >
                <option value="low">Low</option>
                <option value="normal">Normal</option>
                <option value="high">High</option>
                <option value="urgent">Urgent</option>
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

          {!reviewStep && (
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-4 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-xs font-semibold text-slate-800">
                    Voice Grievance Intake (Optional)
                  </div>
                  <div className="text-[11px] text-slate-500">
                    Record or upload an audio clip (EN / HI / MR). You can review and edit the transcript before submitting.
                  </div>
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={busy || voiceBusy}
                    onClick={() => void toggleRecording()}
                    className={`rounded-lg px-3 py-1.5 text-xs font-semibold ${
                      recording
                        ? "bg-rose-600 text-white hover:bg-rose-700"
                        : "border border-slate-300 bg-white text-slate-700 hover:bg-slate-100"
                    } disabled:opacity-50`}
                  >
                    {recording ? "Stop Recording" : "Record Voice"}
                  </button>
                  <label className="cursor-pointer rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100">
                    Upload Audio
                    <input
                      type="file"
                      accept="audio/*,.ogg,.mp3,.wav,.m4a,.webm"
                      disabled={busy || voiceBusy || recording}
                      onChange={(e) => void handleAudioFileSelected(e)}
                      className="hidden"
                    />
                  </label>
                </div>
              </div>
              {voiceStatus && (
                <div className="text-xs text-sky-800 bg-sky-50 border border-sky-200 rounded px-2.5 py-1.5">
                  {voiceStatus}
                </div>
              )}
            </div>
          )}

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
