import assert from "node:assert/strict";
import test from "node:test";
import { apiFetch, parseApiErrorPayload, tokenResponseToSession } from "../src/lib/api.ts";
import {
  applyRealtimeEvent,
  persistAuthSession,
  restoreAuthSession,
  type StorageLike,
} from "../src/lib/sessionState.ts";
import type {
  ModelDriftReport,
  OperationalStatus,
  RealtimeEventPayload,
} from "../src/lib/types.ts";

test("applyRealtimeEvent increments monotonic eventSeq beyond 25 buffered events", () => {
  let events: RealtimeEventPayload[] = [];
  let eventSeq = 0;

  for (let i = 1; i <= 40; i += 1) {
    const res = applyRealtimeEvent(
      events,
      eventSeq,
      {
        event_id: `evt-${i}`,
        sequence: i,
        event_type: "complaint.updated",
        timestamp: "2026-12-06T12:00:00Z",
        complaint_id: "HF-2026-12345678",
        department_code: "sanitation",
        incident_id: null,
        payload: { i },
      },
      25,
    );
    assert.equal(res.accepted, true);
    events = res.events;
    eventSeq = res.eventSeq;
  }

  assert.equal(events.length, 25);
  assert.equal(events[0]?.event_id, "evt-40");
  assert.equal(eventSeq, 40);

  // Duplicate event within buffer must be ignored without advancing eventSeq
  const dup = applyRealtimeEvent(events, eventSeq, events[0]!, 25);
  assert.equal(dup.accepted, false);
  assert.equal(dup.eventSeq, 40);
});

test("parseApiErrorPayload extracts 422 FastAPI validation arrays and custom details", () => {
  const pydanticErr = parseApiErrorPayload(422, {
    code: "http_422",
    message: "Validation failed",
    request_id: "req-422",
    detail: [
      { loc: ["body", "description"], msg: "String should have at least 15 characters" },
      { loc: ["body", "location"], msg: "Field required" },
    ],
  });
  assert.equal(pydanticErr.code, "http_422");
  assert.equal(pydanticErr.requestId, "req-422");
  assert.match(pydanticErr.message, /description: String should have at least 15 characters/);
  assert.match(pydanticErr.message, /location: Field required/);

  const detailStr = parseApiErrorPayload(403, { detail: "Forbidden scope" });
  assert.equal(detailStr.message, "Forbidden scope");

  const fallback = parseApiErrorPayload(500, null);
  assert.equal(fallback.message, "Backend request failed (500)");
  assert.equal(fallback.code, "http_500");
});

test("persistAuthSession and restoreAuthSession survive restricted/throwing sessionStorage", () => {
  const failingStorage: StorageLike = {
    getItem() {
      throw new Error("SecurityError");
    },
    setItem() {
      throw new Error("QuotaExceededError");
    },
    removeItem() {
      throw new Error("SecurityError");
    },
  };

  const session = tokenResponseToSession({
    access_token: "tok-123",
    token_type: "bearer",
    expires_in: 3600,
    actor_id: "SUP-1",
    role: "supervisor",
    department_code: "sanitation",
    scopes: ["staff:read"],
  });

  // Must not throw under restricted private-mode/quota errors
  persistAuthSession(session, failingStorage);
  assert.equal(restoreAuthSession(failingStorage), null);

  // Healthy storage round-trips and evicts expired tokens
  const store = new Map<string, string>();
  const memoryStorage: StorageLike = {
    getItem: (k) => store.get(k) ?? null,
    setItem: (k, v) => {
      store.set(k, v);
    },
    removeItem: (k) => {
      store.delete(k);
    },
  };
  persistAuthSession(session, memoryStorage);
  const restored = restoreAuthSession(memoryStorage);
  assert.equal(restored?.actorId, "SUP-1");
  assert.equal(restored?.departmentCode, "sanitation");

  persistAuthSession({ ...session, expiresAtMs: Date.now() - 1000 }, memoryStorage);
  assert.equal(restoreAuthSession(memoryStorage), null);
});

test("ModelDriftReport and OperationalStatus DTO types match backend fields", () => {
  const drift: ModelDriftReport = {
    model_version: "sla-v1",
    sample_count: 25,
    minimum_required_samples: 20,
    sufficient_samples: true,
    overall_status: "stable",
    feature_reports: [
      {
        feature_name: "department_open_backlog",
        psi: 0.04,
        status: "stable",
        baseline_mean: 4.2,
        recent_mean: 4.5,
      },
    ],
    note: "Healthy distribution",
  };
  const ops: OperationalStatus = {
    environment: "staging",
    database_status: "healthy",
    database_backend: "postgres",
    ai_provider: "mock",
    embedding_provider: "mock",
    telegram_configured: false,
    whatsapp_provider: "mock",
    whatsapp_configured: true,
    langfuse_enabled: false,
    langfuse_configured: false,
    notifications_enabled: true,
    rate_limit_enabled: true,
    failed_notifications_persisted: 0,
    failed_webhooks_persisted: 0,
    telemetry: {
      ai_failures: 0,
      notification_failures: 0,
      webhook_failures: 0,
      sla_prediction_failures: 0,
      embedding_failures: 0,
      retrieval_failures: 0,
      worker_status: "healthy",
      worker_last_heartbeat: "2026-12-06T12:00:00Z",
      worker_iterations: 7,
      worker_stale: false,
      recent_failures: [],
    },
    readiness_warnings: [],
    checked_at: "2026-12-06T12:00:00Z",
  };
  assert.equal(drift.feature_reports[0]?.feature_name, "department_open_backlog");
  assert.equal(ops.telemetry.worker_iterations, 7);
});

test("apiFetch serializes object bodies once and never double-stringifies JSON strings", async () => {
  const capturedBodies: Array<string | undefined> = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async (_url: unknown, init?: RequestInit) => {
    capturedBodies.push(typeof init?.body === "string" ? init.body : undefined);
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;

  try {
    await apiFetch("/complaints", {
      method: "POST",
      body: { category_code: "academic_support", confirmed_by_submitter: true },
    });
    await apiFetch("/complaints", {
      method: "POST",
      body: JSON.stringify({ category_code: "academic_support", confirmed_by_submitter: true }),
    });
  } finally {
    globalThis.fetch = originalFetch;
  }

  assert.equal(capturedBodies.length, 2);
  assert.deepEqual(JSON.parse(capturedBodies[0] ?? "{}"), {
    category_code: "academic_support",
    confirmed_by_submitter: true,
  });
  assert.deepEqual(JSON.parse(capturedBodies[1] ?? "{}"), {
    category_code: "academic_support",
    confirmed_by_submitter: true,
  });
});
