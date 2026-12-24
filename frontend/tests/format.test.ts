import assert from "node:assert/strict";
import test from "node:test";
import {
  citizenConfirmed,
  citizenProgress,
  hoursLeft,
  policyReason,
  shortCategory,
  timeLeft,
} from "../src/lib/format.ts";

test("timeLeft counts down in hours, then days, and says when the target has passed", () => {
  const sent = "2026-12-23T12:00:00Z";
  const at = (iso: string) => new Date(iso).getTime();
  assert.equal(timeLeft(hoursLeft(sent, 1, at("2026-12-23T12:30:00Z"))), "23 hours left");
  assert.equal(timeLeft(hoursLeft(sent, 5, at("2026-12-24T12:00:00Z"))), "4 days left");
  assert.equal(timeLeft(hoursLeft(sent, 1, at("2026-12-24T11:30:00Z"))), "Less than 1 hour left");
  assert.equal(timeLeft(hoursLeft(sent, 1, at("2026-12-24T13:30:00Z"))), "Overdue by 1 hour");
  assert.equal(timeLeft(hoursLeft(sent, 1, at("2026-12-28T12:00:00Z"))), "Overdue by 4 days");
});

test("citizenProgress asks for an answer only when the citizen must act", () => {
  assert.equal(citizenProgress("resolution_proposed").needsAnswer, true);
  assert.equal(citizenProgress("clarification_requested").needsAnswer, true);
  assert.equal(citizenProgress("under_review").needsAnswer, undefined);
  assert.equal(citizenProgress("reopened").label, "Reopened");
  assert.equal(citizenProgress("a_status_added_later").label, "With department");
});

test("citizenConfirmed holds only for the latest fix, until it is disputed or replaced", () => {
  const c = {
    status: "under_review",
    resolution_proposed_at: "2026-12-23T12:00:00Z",
    citizen_resolution_confirmed_at: "2026-12-23T13:00:00Z",
    last_disputed_at: null,
  };
  assert.equal(citizenConfirmed(c), true);
  assert.equal(citizenConfirmed({ ...c, last_disputed_at: "2026-12-23T11:00:00Z" }), true);
  assert.equal(citizenConfirmed({ ...c, last_disputed_at: "2026-12-23T14:00:00Z" }), false);
  assert.equal(citizenConfirmed({ ...c, resolution_proposed_at: "2026-12-23T14:00:00Z" }), false);
  assert.equal(citizenConfirmed({ ...c, citizen_resolution_confirmed_at: null }), false);
  assert.equal(citizenConfirmed({ ...c, status: "resolved" }), false);
});

test("labels drop machine codes and the category group", () => {
  assert.equal(shortCategory("वीज: उघडी तार"), "उघडी तार");
  assert.equal(shortCategory("Potholes"), "Potholes");
  assert.equal(policyReason("identity_hiding_enabled: Names are masked."), "Names are masked.");
  assert.equal(policyReason("Target: 1 day"), "Target: 1 day");
});
