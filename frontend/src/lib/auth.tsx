"use client";

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import { API_BASE_URL, apiFetch } from "./api";
import { applyRealtimeEvent, persistAuthSession, restoreAuthSession } from "./sessionState";
import type { AuthSession, RealtimeEventPayload } from "./types";

interface AuthContextValue {
  session: AuthSession | null;
  ready: boolean;
  setSession: (session: AuthSession | null) => void;
  logout: () => void;
  realtimeConnected: boolean;
  eventSeq: number;
  events: RealtimeEventPayload[];
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [session, setSessionState] = useState<AuthSession | null>(null);
  const [ready, setReady] = useState(false);
  const [realtimeConnected, setRealtimeConnected] = useState(false);
  const [eventSeq, setEventSeq] = useState(0);
  const [events, setEvents] = useState<RealtimeEventPayload[]>([]);

  useEffect(() => {
    const restored = restoreAuthSession();
    setSessionState(restored);
    setReady(true);
  }, []);

  const setSession = useCallback((next: AuthSession | null) => {
    setSessionState(next);
    persistAuthSession(next);
  }, []);

  const logout = useCallback(() => {
    setSessionState(null);
    persistAuthSession(null);
    setRealtimeConnected(false);
  }, []);

  useEffect(() => {
    if (!session?.accessToken) {
      setRealtimeConnected(false);
      return;
    }

    let cancelled = false;
    let source: EventSource | null = null;
    let retry: ReturnType<typeof setTimeout> | undefined;

    const connect = async () => {
      try {
        const res = await apiFetch<{ ticket: string; expires_in: number }>("/realtime/ticket", {
          method: "POST",
          token: session.accessToken,
        });
        if (cancelled) return;
        const streamUrl = `${API_BASE_URL}/events/stream?ticket=${encodeURIComponent(res.ticket)}`;
        source = new EventSource(streamUrl);
        source.onopen = () => {
          if (!cancelled) setRealtimeConnected(true);
        };
        source.onerror = () => {
          if (cancelled) return;
          setRealtimeConnected(false);
          // A stream ticket works once, so the browser's own reconnect is refused. Get a new one.
          source?.close();
          clearTimeout(retry);
          retry = setTimeout(() => void connect(), 5000);
        };
        source.onmessage = (msg) => {
          if (cancelled || !msg.data) return;
          try {
            const payload = JSON.parse(msg.data) as RealtimeEventPayload;
            if (payload && typeof payload.event_id === "string") {
              setEvents((prev) => {
                const applied = applyRealtimeEvent(prev, eventSeq, payload, 25);
                if (applied.accepted) {
                  setEventSeq(applied.eventSeq);
                }
                return applied.events;
              });
            }
          } catch {
            // Ignore non-JSON keepalive frames
          }
        };
      } catch {
        if (!cancelled) setRealtimeConnected(false);
      }
    };

    void connect();

    return () => {
      cancelled = true;
      clearTimeout(retry);
      source?.close();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session?.accessToken]);

  const value = useMemo<AuthContextValue>(
    () => ({
      session,
      ready,
      setSession,
      logout,
      realtimeConnected,
      eventSeq,
      events,
    }),
    [session, ready, setSession, logout, realtimeConnected, eventSeq, events],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return ctx;
}

