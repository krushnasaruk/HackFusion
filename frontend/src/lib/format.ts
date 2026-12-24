export const STAFF_STATUS: Record<string, string> = {
  submitted: "Received",
  awaiting_review: "Awaiting review",
  under_review: "Under review",
  assigned: "Assigned",
  in_progress: "In progress",
  awaiting_citizen_clarification: "Waiting for citizen",
  clarification_requested: "Waiting for citizen",
  resolution_proposed: "Fix proposed",
  resolved: "Resolved",
  reopened: "Reopened",
  escalated: "Escalated",
  closed: "Closed",
  rejected: "Not accepted",
};

export const CITIZEN_STEPS = ["Received", "With department", "Fix proposed", "Resolved"];

interface CitizenProgress {
  label: string;
  /** Index into CITIZEN_STEPS. */
  step: number;
  next: string;
  needsAnswer?: boolean;
}

const WITH_DEPARTMENT: CitizenProgress = {
  label: "With department",
  step: 1,
  next: "An officer is working on it.",
};
const QUESTION: CitizenProgress = {
  label: "Your answer needed",
  step: 1,
  next: "The officer has a question for you.",
  needsAnswer: true,
};
const DONE: CitizenProgress = { label: "Resolved", step: 3, next: "This complaint is finished." };

const CITIZEN_PROGRESS: Record<string, CitizenProgress> = {
  clarification_requested: QUESTION,
  awaiting_citizen_clarification: QUESTION,
  resolution_proposed: {
    label: "Fix proposed",
    step: 2,
    next: "Tell us if it is really fixed.",
    needsAnswer: true,
  },
  // Not a backend status: under_review after the citizen said yes. See citizenConfirmed.
  fix_confirmed: {
    label: "Fix confirmed",
    step: 2,
    next: "You said it is fixed. A supervisor checks it once more, then it closes.",
  },
  resolved: DONE,
  closed: DONE,
  reopened: {
    label: "Reopened",
    step: 1,
    next: "You said it was not fixed. An officer will look again.",
  },
  submitted: { label: "Received", step: 0, next: "An officer will read it next." },
  awaiting_review: { label: "Received", step: 0, next: "An officer will read it next." },
};

export function citizenProgress(status: string): CitizenProgress {
  return CITIZEN_PROGRESS[status] ?? WITH_DEPARTMENT;
}

/** The citizen accepted the latest fix, and the case waits only for a supervisor to close it. */
export function citizenConfirmed(c: {
  status: string;
  resolution_proposed_at: string | null;
  citizen_resolution_confirmed_at: string | null;
  last_disputed_at: string | null;
}): boolean {
  if (c.status !== "under_review" || !c.resolution_proposed_at || !c.citizen_resolution_confirmed_at) return false;
  const confirmed = Date.parse(c.citizen_resolution_confirmed_at);
  return (
    confirmed >= Date.parse(c.resolution_proposed_at) &&
    (!c.last_disputed_at || confirmed >= Date.parse(c.last_disputed_at))
  );
}

export const CHANNEL_LABEL: Record<string, string> = {
  web: "the website",
  whatsapp: "WhatsApp",
  telegram: "Telegram",
  api: "another system",
};

export const LANGUAGE_LABEL: Record<string, string> = {
  en: "English",
  hi: "Hindi",
  mr: "Marathi",
};

export const UPDATE_LABEL: Record<string, string> = {
  internal_note: "Internal note",
  clarification_request: "Question from the officer",
  clarification_response: "Answer from the citizen",
  resolution_proposal: "Fix proposed",
  resolution_dispute: "Citizen says it is not fixed",
  escalation_note: "Escalated",
};

/** "under_review" becomes "Under review". */
export function humanize(value: string): string {
  const text = value.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** "Water Supply: Pipeline leak" becomes "Pipeline leak". */
export function shortCategory(label: string): string {
  const cut = label.indexOf(": ");
  return cut === -1 ? label : label.slice(cut + 2);
}

/** Policy reasons arrive as "machine_code: Sentence."; people need only the sentence. */
export function policyReason(reason: string): string {
  return reason.replace(/^[a-z0-9_]+:\s+/, "");
}

export function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`;
}

export function hoursLeft(createdAt: string, targetDays: number, now = Date.now()): number {
  return (new Date(createdAt).getTime() - now) / 3_600_000 + targetDays * 24;
}

export function timeLeft(hours: number): string {
  const size = Math.abs(hours);
  const amount =
    size < 1
      ? "less than 1 hour"
      : size < 48
        ? plural(Math.floor(size), "hour")
        : plural(Math.floor(size / 24), "day");
  return hours < 0 ? `Overdue by ${amount}` : `${amount.charAt(0).toUpperCase()}${amount.slice(1)} left`;
}

export function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString("en-IN", {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

export function formatDateTime(iso: string): string {
  return new Date(iso).toLocaleString("en-IN", {
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
  });
}
