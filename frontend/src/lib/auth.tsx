"use client";

import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import { API_BASE_URL, apiFetch } from "@/lib/api";
import {
  applyRealtimeEvent,
  persistAuthSession,
  restoreAuthSession,
} from "@/lib/sessionState";
import { AuthSession, RealtimeEventPayload, RealtimeTicketResponse } from "@/lib/types";

interface AuthContextValue {
  session: AuthSession | null;
  ready: boolean;
  setSession: (next: AuthSession | null) => void;
  logout: () => void;
  realtimeConnected: boolean;
  recentEvents: RealtimeEventPayload[];
  eventSeq: number;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [session, setSessionState] = useState<AuthSession | null>(null);
  const [ready, setReady] = useState(false);
  const [realtimeConnected, setRealtimeConnected] = useState(false);
  const [recentEvents, setRecentEvents] = useState<RealtimeEventPayload[]>([]);
  const [eventSeq, setEventSeq] = useState(0);

  useEffect(() => {
    const restored = restoreAuthSession(
      typeof window !== "undefined" ? window.sessionStorage : null,
    );
    if (restored) {
      setSessionState(restored);
    }
    setReady(true);
  }, []);

  const setSession = useCallback((next: AuthSession | null) => {
    setSessionState(next);
    persistAuthSession(next, typeof window !== "undefined" ? window.sessionStorage : null);
    if (!next) {
      setRecentEvents([]);
      setEventSeq(0);
    }
  }, []);

  const logout = useCallback(() => {
    setSession(null);
  }, [setSession]);

  // Verify token validity on mount if restored from sessionStorage
  useEffect(() => {
    if (!session?.accessToken) return;
    let active = true;
    apiFetch<{ actor_id: string }>("/auth/context", {
      token: session.accessToken,
      onUnauthorized: () => {
        if (active) setSession(null);
      },
    }).catch(() => {
      // Ignore transient network errors when offline
    });
    return () => {
      active = false;
    };
  }, [session?.accessToken, setSession]);

  // Real-time SSE connection with automatic reconnect & Last-Event-ID deduplication
  useEffect(() => {
    if (!session?.accessToken) {
      setRealtimeConnected(false);
      return;
    }

    let closed = false;
    let source: EventSource | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let lastEventId = "";

    const connect = async () => {
      if (closed || !session?.accessToken) return;
      let ticket = "";
      try {
        const issued = await apiFetch<RealtimeTicketResponse>("/realtime/ticket", {
          method: "POST",
          token: session.accessToken,
          onUnauthorized: () => {
            if (!closed) setSession(null);
          },
        });
        ticket = issued.ticket;
      } catch {
        if (!closed) {
          setRealtimeConnected(false);
          reconnectTimer = setTimeout(() => {
            void connect();
          }, 4000);
        }
        return;
      }
      if (closed || !ticket) return;

      const params = new URLSearchParams({ ticket });
      if (lastEventId) {
        params.set("cursor", lastEventId);
      }
      const url = `${API_BASE_URL}/events/stream?${params.toString()}`;
      source = new EventSource(url);

      source.onopen = () => {
        if (!closed) setRealtimeConnected(true);
      };

      const eventNames = [
        "complaint.created",
        "complaint.assigned",
        "complaint.status_changed",
        "complaint.clarification_requested",
        "complaint.clarification_received",
        "complaint.resolution_proposed",
        "complaint.resolution_confirmed",
        "complaint.reopened",
        "complaint.escalated",
        "incident.updated",
        "recommendation.updated",
        "notification.updated",
      ];

      for (const evName of eventNames) {
        source.addEventListener(evName, (ev: MessageEvent) => {
          try {
            const parsed = JSON.parse(String(ev.data)) as RealtimeEventPayload;
            if (parsed.event_id) {
              lastEventId = parsed.event_id;
            }
            setRecentEvents((prev) => {
              const nextState = applyRealtimeEvent(prev, 0, parsed, 25);
              if (nextState.accepted) {
                setEventSeq((seq) => seq + 1);
              }
              return nextState.events;
            });
          } catch {
            // Skip malformed event frames cleanly
          }
        });
      }

      source.onerror = () => {
        if (closed) return;
        setRealtimeConnected(false);
        source?.close();
        reconnectTimer = setTimeout(() => {
          void connect();
        }, 4000);
      };
    };

    void connect();

    return () => {
      closed = true;
      setRealtimeConnected(false);
      source?.close();
      if (reconnectTimer) clearTimeout(reconnectTimer);
    };
  }, [session?.accessToken, setSession]);

  return (
    <AuthContext.Provider
      value={{ session, ready, setSession, logout, realtimeConnected, recentEvents, eventSeq }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider.");
  }
  return ctx;
}
