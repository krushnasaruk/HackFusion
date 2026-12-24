import type { AuthSession, RealtimeEventPayload } from "./types.ts";

export const AUTH_STORAGE_KEY = "hackfusion.auth.session";

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export function applyRealtimeEvent(
  events: RealtimeEventPayload[],
  eventSeq: number,
  incoming: RealtimeEventPayload,
  maxBuffered = 25,
): { accepted: boolean; events: RealtimeEventPayload[]; eventSeq: number } {
  if (events.some((ev) => ev.event_id === incoming.event_id)) {
    return { accepted: false, events, eventSeq };
  }
  const nextEvents = [incoming, ...events].slice(0, maxBuffered);
  const nextSeq = Math.max(eventSeq + 1, incoming.sequence);
  return { accepted: true, events: nextEvents, eventSeq: nextSeq };
}

export function persistAuthSession(
  session: AuthSession | null,
  storage?: StorageLike | null,
): void {
  const target =
    storage !== undefined
      ? storage
      : typeof window !== "undefined"
        ? window.sessionStorage
        : null;
  if (!target) return;
  try {
    if (!session) {
      target.removeItem(AUTH_STORAGE_KEY);
      return;
    }
    target.setItem(AUTH_STORAGE_KEY, JSON.stringify(session));
  } catch {
    // Ignore private-mode / quota errors
  }
}

export function restoreAuthSession(storage?: StorageLike | null): AuthSession | null {
  const target =
    storage !== undefined
      ? storage
      : typeof window !== "undefined"
        ? window.sessionStorage
        : null;
  if (!target) return null;
  try {
    const raw = target.getItem(AUTH_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<AuthSession>;
    if (
      !parsed.accessToken ||
      !parsed.actorId ||
      !parsed.role ||
      typeof parsed.expiresAtMs !== "number"
    ) {
      return null;
    }
    if (parsed.expiresAtMs <= Date.now()) {
      target.removeItem(AUTH_STORAGE_KEY);
      return null;
    }
    return {
      accessToken: parsed.accessToken,
      actorId: parsed.actorId,
      role: parsed.role,
      departmentCode: parsed.departmentCode ?? null,
      scopes: Array.isArray(parsed.scopes) ? parsed.scopes : [],
      expiresAtMs: parsed.expiresAtMs,
    };
  } catch {
    return null;
  }
}

