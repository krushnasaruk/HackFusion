"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { AppShell } from "@/components/AppShell";
import { Field, Notice } from "@/components/ui";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";

type FormLanguage = "en" | "hi" | "mr";

interface CategoryOption {
  category_code: string;
  labels: Record<FormLanguage, string>;
  is_sensitive: boolean | null;
}

interface AITriageDraftResponse {
  execution_id: string;
  suggested_category_code: string | null;
  location: {
    landmark: string | null;
    locality: string | null;
    taluka: string | null;
    jurisdiction: string | null;
  } | null;
  clarification: { question: string } | null;
  policy_decision: { requires_human_review: boolean } | null;
}

interface ComplaintCreatedResponse {
  complaint_id: string;
  status: string;
  category_label: string;
}

const LANGUAGES: Array<[FormLanguage, string]> = [
  ["en", "English"],
  ["hi", "हिन्दी"],
  ["mr", "मराठी"],
];
const URGENCY = [
  ["low", "Low"],
  ["normal", "Normal"],
  ["high", "High"],
  ["urgent", "Urgent"],
] as const;

export default function CitizenSubmitGrievancePage() {
  const { session, logout } = useAuth();
  const [language, setLanguage] = useState<FormLanguage>("en");
  const [categoryCode, setCategoryCode] = useState("");
  const [categories, setCategories] = useState<CategoryOption[]>([]);
  const [urgency, setUrgency] = useState<(typeof URGENCY)[number][0]>("normal");
  const [location, setLocation] = useState("");
  const [description, setDescription] = useState("");
  const [aiDraft, setAiDraft] = useState<AITriageDraftResponse | null>(null);
  const [reviewStep, setReviewStep] = useState(false);
  const [created, setCreated] = useState<ComplaintCreatedResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const token = session?.accessToken;
  useEffect(() => {
    if (!token) return;
    let active = true;
    apiFetch<{ items: CategoryOption[] }>("/categories?limit=200", { token, onUnauthorized: logout })
      .then((res) => {
        if (active) setCategories(res.items);
      })
      .catch((err: unknown) => {
        if (active) {
          setError(err instanceof ApiError ? err.message : "We could not load the list of problem types. Please reload the page.");
        }
      });
    return () => {
      active = false;
    };
  }, [token, logout]);

  const selectedCategory = categories.find((c) => c.category_code === categoryCode);
  const suggestedCategory = categories.find(
    (c) => c.category_code === aiDraft?.suggested_category_code,
  );

  const runAiAssist = async () => {
    if (!session?.accessToken || description.trim().length < 10) {
      setError("Write at least 10 characters first, then we can suggest a type.");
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
      const place = [res.location?.landmark, res.location?.locality, res.location?.taluka]
        .filter(Boolean)
        .join(", ");
      if (place && !location.trim()) {
        setLocation(place);
      }
      const suggested = res.suggested_category_code;
      if (suggested && categories.some((c) => c.category_code === suggested)) {
        setCategoryCode(suggested);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "We could not suggest a type. Please choose one yourself.");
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
      setError(err instanceof ApiError ? err.message : "Your report was not sent. Nothing you wrote is lost. Please try again.");
    } finally {
      setBusy(false);
    }
  };

  if (created) {
    return (
      <AppShell
        allowedRoles={["student"]}
        title="We have your report"
        subtitle="Keep this number. You need it to follow your complaint."
        lead={
          <p className="text-[34px] leading-10 font-bold tracking-tight tabular-nums">
            {created.complaint_id}
          </p>
        }
      >
        <div>
          <p className="max-w-[60ch] text-[18px] leading-7">
            An officer will read it next. We tell you here when something changes.
          </p>
          <div className="mt-7 flex flex-wrap gap-3">
            <Link href={`/track/${created.complaint_id}`} className="btn btn-primary">
              Follow this complaint
            </Link>
            <button
              type="button"
              onClick={() => {
                setCreated(null);
                setReviewStep(false);
                setDescription("");
                setLocation("");
                setCategoryCode("");
                setUrgency("normal");
                setAiDraft(null);
              }}
              className="btn btn-ghost"
            >
              Report another problem
            </button>
          </div>
        </div>
      </AppShell>
    );
  }

  return (
    <AppShell
      allowedRoles={["student"]}
      title={reviewStep ? "Check before sending" : "Report a problem"}
      subtitle={
        reviewStep
          ? "Is everything right? You can still go back and change it."
          : "Write in English, Hindi or Marathi. District rules decide which department gets it."
      }
    >
      {error && <Notice tone="error">{error}</Notice>}

      <div className="grid gap-x-20 gap-y-12 lg:grid-cols-[minmax(0,1.7fr)_minmax(0,1fr)]">
        <form onSubmit={handleSubmit} className="max-w-[760px] text-[18px]">
          {reviewStep ? (
            <dl className="space-y-6">
              {(
                [
                  ["What is wrong", description.trim()],
                  ["Type of problem", selectedCategory?.labels[language]],
                  ["Place", location.trim()],
                  ["Urgency", URGENCY.find(([value]) => value === urgency)?.[1]],
                  ["Language", LANGUAGES.find(([code]) => code === language)?.[1]],
                ] as const
              ).map(([term, value]) => (
                <div key={term}>
                  <dt className="text-[16px] text-iron">{term}</dt>
                  <dd className="mt-1 text-[20px] leading-8 whitespace-pre-wrap">{value}</dd>
                </div>
              ))}
            </dl>
          ) : (
            <div className="space-y-9">
              <fieldset>
                <legend className="mb-3 font-semibold">Your language</legend>
                <div className="flex flex-wrap gap-3">
                  {LANGUAGES.map(([code, label]) => (
                    <label key={code} className="choice" lang={code}>
                      <input
                        type="radio"
                        name="language"
                        className="sr-only"
                        checked={language === code}
                        onChange={() => setLanguage(code)}
                      />
                      {label}
                    </label>
                  ))}
                </div>
              </fieldset>

              <div>
                <Field
                  id="description"
                  label="What is wrong?"
                  hint="Say what happened and since when. Leave out names and phone numbers."
                >
                  <textarea
                    id="description"
                    rows={5}
                    required
                    minLength={10}
                    value={description}
                    onChange={(e) => setDescription(e.target.value)}
                    className="input text-[18px]"
                  />
                </Field>
                <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-2">
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void runAiAssist()}
                    className="btn btn-ghost"
                  >
                    {busy ? "Reading" : "Suggest the type for me"}
                  </button>
                  <span className="text-[16px] text-iron">AI reads your words. You decide.</span>
                </div>
                {aiDraft && (
                  <div role="status" className="mt-4 rounded-[4px] bg-brand-100 p-5 text-[17px] leading-7">
                    <p>
                      <span className="font-semibold">AI suggestion: </span>
                      {suggestedCategory?.labels[language] ??
                        "no clear match. Please choose the type below."}
                    </p>
                    {suggestedCategory && <p>We filled it in below. Change it if it is wrong.</p>}
                    {aiDraft.clarification && (
                      <p className="mt-2">
                        <span className="font-semibold">It would help to add: </span>
                        {aiDraft.clarification.question}
                      </p>
                    )}
                  </div>
                )}
              </div>

              <Field id="category" label="Type of problem">
                <select
                  id="category"
                  required
                  value={categoryCode}
                  onChange={(e) => setCategoryCode(e.target.value)}
                  className="input text-[18px]"
                >
                  <option value="" disabled>
                    Choose a type
                  </option>
                  {categories.map((c) => (
                    <option key={c.category_code} value={c.category_code}>
                      {c.labels[language]}
                    </option>
                  ))}
                </select>
              </Field>
              {selectedCategory?.is_sensitive && (
                <p className="rounded-[4px] bg-brand-100 p-5 text-[17px] leading-7">
                  This type is confidential. Your identity is hidden from the officer, and a person
                  always handles it.
                </p>
              )}

              <Field
                id="location"
                label="Where is it?"
                hint="Street, landmark, village and taluka. For example: near the bus stand, Shivaji Nagar, Nanded"
              >
                <input
                  id="location"
                  type="text"
                  required
                  minLength={2}
                  value={location}
                  onChange={(e) => setLocation(e.target.value)}
                  className="input text-[18px]"
                />
              </Field>

              <fieldset>
                <legend className="mb-3 font-semibold">How urgent is it?</legend>
                <div className="flex flex-wrap gap-3">
                  {URGENCY.map(([value, label]) => (
                    <label key={value} className="choice">
                      <input
                        type="radio"
                        name="urgency"
                        className="sr-only"
                        checked={urgency === value}
                        onChange={() => setUrgency(value)}
                      />
                      {label}
                    </label>
                  ))}
                </div>
              </fieldset>
            </div>
          )}

          <div className="mt-10 flex flex-wrap gap-3">
            <button type="submit" disabled={busy} className="btn btn-primary">
              {!reviewStep ? "Check my report" : busy ? "Sending" : "Send report"}
            </button>
            {reviewStep && (
              <button
                type="button"
                disabled={busy}
                onClick={() => setReviewStep(false)}
                className="btn btn-ghost"
              >
                Change something
              </button>
            )}
          </div>
        </form>

        <aside className="space-y-10">
          <div className="rounded-[4px] bg-brand-ink p-7 text-white">
            <h2 className="text-[24px] leading-8 font-bold tracking-tight">Is someone in danger?</h2>
            <p className="mt-2 text-[17px] leading-7">
              Do not wait for this form. Call the emergency number now.
            </p>
            <a href="tel:112" className="btn mt-5 rounded-[4px] bg-white text-brand-ink focus-visible:outline-white">
              Call 112
            </a>
          </div>
          <div>
            <h2 className="text-[22px] font-bold tracking-tight">After you send it</h2>
            <ul className="mt-3 space-y-3 text-[17px] leading-7 text-iron">
              <li>You get a complaint number.</li>
              <li>An officer in the right department reads it.</li>
              <li>You confirm or reject the fix before it closes.</li>
            </ul>
          </div>
        </aside>
      </div>
    </AppShell>
  );
}
