import type { AuthSession, RealtimeEventPayload } from "./types";

export const AUTH_STORAGE_KEY = "hackfusion.auth.session.v1";

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export function restoreAuthSession(storage?: StorageLike | null): AuthSession | null {
  if (!storage) return null;
  try {
    const raw = storage.getItem(AUTH_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as AuthSession;
    if (parsed.accessToken && parsed.expiresAtMs > Date.now()) {
      return parsed;
    }
    storage.removeItem(AUTH_STORAGE_KEY);
    return null;
  } catch {
    try {
      storage.removeItem(AUTH_STORAGE_KEY);
    } catch {
      // Ignore storage removal errors in restricted browser modes
    }
    return null;
  }
}

export function persistAuthSession(
  next: AuthSession | null,
  storage?: StorageLike | null,
): void {
  if (!storage) return;
  try {
    if (next) {
      storage.setItem(AUTH_STORAGE_KEY, JSON.stringify(next));
    } else {
      storage.removeItem(AUTH_STORAGE_KEY);
    }
  } catch {
    // Ignore private browsing or storage quota errors without breaking auth state
  }
}

export function applyRealtimeEvent(
  prevEvents: RealtimeEventPayload[],
  prevSeq: number,
  incoming: RealtimeEventPayload,
  maxRecent = 25,
): { events: RealtimeEventPayload[]; eventSeq: number; accepted: boolean } {
  if (incoming.event_id && prevEvents.some((existing) => existing.event_id === incoming.event_id)) {
    return { events: prevEvents, eventSeq: prevSeq, accepted: false };
  }
  return {
    events: [incoming, ...prevEvents].slice(0, maxRecent),
    eventSeq: prevSeq + 1,
    accepted: true,
  };
}
