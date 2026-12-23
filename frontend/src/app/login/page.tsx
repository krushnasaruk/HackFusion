"use client";

import React, { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { KeyRound, Shield, UserCheck } from "lucide-react";
import { ApiError, apiFetch, tokenResponseToSession } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { AuthTokenResponse, Channel, CitizenChallengeResponse, Role } from "@/lib/types";

type ModeTab = "staff" | "citizen" | "token";

function decodeJwtMetadata(token: string): {
  expiresAtMs: number;
  departmentCode: string | null;
} {
  try {
    const parts = token.split(".");
    if (parts.length !== 3) {
      return { expiresAtMs: Date.now() + 3600 * 1000, departmentCode: null };
    }
    const b64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = b64 + "=".repeat((4 - (b64.length % 4)) % 4);
    const parsed = JSON.parse(atob(padded)) as {
      exp?: unknown;
      department_code?: unknown;
    };
    const expiresAtMs =
      typeof parsed.exp === "number" && Number.isFinite(parsed.exp)
        ? parsed.exp * 1000
        : Date.now() + 3600 * 1000;
    const departmentCode =
      typeof parsed.department_code === "string" && parsed.department_code.trim()
        ? parsed.department_code.trim().toLowerCase()
        : null;
    return { expiresAtMs, departmentCode };
  } catch {
    return { expiresAtMs: Date.now() + 3600 * 1000, departmentCode: null };
  }
}

export default function LoginPage() {
  const { setSession } = useAuth();
  const router = useRouter();
  const [tab, setTab] = useState<ModeTab>("staff");

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");

  const [complaintId, setComplaintId] = useState("");
  const [channel, setChannel] = useState<Channel>("telegram");
  const [channelRef, setChannelRef] = useState("");
  const [challengeId, setChallengeId] = useState<string | null>(null);
  const [challengeNotice, setChallengeNotice] = useState<string | null>(null);
  const [verificationCode, setVerificationCode] = useState("");

  const [bearerInput, setBearerInput] = useState("");
  const [demoAvailable, setDemoAvailable] = useState(false);
  const [demoDepts, setDemoDepts] = useState<Array<{ department_code: string; department_name: string }>>([]);
  const [demoRole, setDemoRole] = useState<"officer" | "supervisor" | "admin">("officer");
  const [demoDept, setDemoDept] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    void apiFetch<{ demo_mode_available?: boolean }>("/meta")
      .then(async (meta) => {
        if (!active || !meta.demo_mode_available) return;
        setDemoAvailable(true);
        try {
          const depts = await apiFetch<{
            items: Array<{ department_code: string; department_name: string }>;
          }>("/auth/demo-departments");
          if (active && depts.items?.length) {
            setDemoDepts(depts.items);
            setDemoDept(depts.items[0].department_code);
          }
        } catch {
          // Optional department list in demo mode
        }
      })
      .catch(() => {
        // Ignore offline meta check
      });
    return () => {
      active = false;
    };
  }, []);

  const handleDemoDepartmentLogin = async () => {
    setError(null);
    setLoading(true);
    try {
      const res = await apiFetch<AuthTokenResponse>("/auth/demo-department", {
        method: "POST",
        body: {
          role: demoRole,
          department_code: demoRole === "admin" ? null : demoDept.trim() || null,
        },
      });
      setSession(tokenResponseToSession(res));
      router.push("/dashboard");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Demo mode login unavailable.");
    } finally {
      setLoading(false);
    }
  };

  const handleStaffLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const res = await apiFetch<AuthTokenResponse>("/auth/login", {
        method: "POST",
        body: { username, password },
      });
      setSession(tokenResponseToSession(res));
      router.push(res.role === "student" ? "/track" : "/dashboard");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to reach authentication service.");
    } finally {
      setLoading(false);
    }
  };

  const handleCitizenLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const cleanedId = complaintId.trim().toUpperCase();
      const cleanedRef = channelRef.trim();
      if (!challengeId) {
        const challenge = await apiFetch<CitizenChallengeResponse>("/auth/citizen/challenge", {
          method: "POST",
          body: {
            complaint_id: cleanedId,
            originating_channel: channel,
            channel_user_ref: cleanedRef,
          },
        });
        setChallengeId(challenge.challenge_id);
        setVerificationCode("");
        setChallengeNotice(
          `Single-use verification code dispatched via ${challenge.originating_channel}. Valid for ${Math.max(1, Math.floor(challenge.expires_in_seconds / 60))} minute(s).`,
        );
        return;
      }

      const res = await apiFetch<AuthTokenResponse>("/auth/citizen/session", {
        method: "POST",
        body: {
          complaint_id: cleanedId,
          originating_channel: channel,
          channel_user_ref: cleanedRef,
          challenge_id: challengeId,
          verification_code: verificationCode.trim(),
        },
      });
      setSession(tokenResponseToSession(res));
      router.push("/track");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Unable to verify grievance ownership.");
    } finally {
      setLoading(false);
    }
  };

  const handleBearerVerify = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const cleaned = bearerInput.replace(/^Bearer\s+/i, "").trim();
      const ctx = await apiFetch<{ actor_id: string; role: Role; scopes: string[] }>(
        "/auth/context",
        { token: cleaned },
      );
      const tokenMeta = decodeJwtMetadata(cleaned);
      setSession({
        accessToken: cleaned,
        actorId: ctx.actor_id,
        role: ctx.role,
        departmentCode: tokenMeta.departmentCode,
        scopes: ctx.scopes,
        expiresAtMs: tokenMeta.expiresAtMs,
      });
      router.push(ctx.role === "student" ? "/track" : "/dashboard");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Token verification failed.");
    } finally {
      setLoading(false);
    }
  };

  return (
    <main className="min-h-screen flex items-center justify-center bg-slate-950 px-4 py-12">
      <div className="w-full max-w-lg bg-white rounded-2xl shadow-xl border border-slate-200 overflow-hidden">
        <div className="bg-slate-900 px-7 py-6 text-white">
          <p className="text-xs font-semibold uppercase tracking-widest text-sky-400">
            HackFusion Grievance Platform
          </p>
          <h1 className="text-2xl font-bold tracking-tight mt-1">Unified Portal Sign-In</h1>
          <p className="text-sm text-slate-300 mt-1">
            Role-protected access for redressal officers, supervisors, and grievance submitters.
          </p>
        </div>

        <div className="grid grid-cols-3 border-b border-slate-200 bg-slate-50 text-xs font-semibold">
          <button
            type="button"
            onClick={() => {
              setTab("staff");
              setError(null);
            }}
            className={`py-3 flex items-center justify-center gap-1.5 border-b-2 cursor-pointer ${
              tab === "staff"
                ? "border-sky-700 text-sky-900 bg-white"
                : "border-transparent text-slate-500 hover:text-slate-800"
            }`}
          >
            <Shield className="w-3.5 h-3.5" />
            Staff Portal
          </button>
          <button
            type="button"
            onClick={() => {
              setTab("citizen");
              setError(null);
            }}
            className={`py-3 flex items-center justify-center gap-1.5 border-b-2 cursor-pointer ${
              tab === "citizen"
                ? "border-sky-700 text-sky-900 bg-white"
                : "border-transparent text-slate-500 hover:text-slate-800"
            }`}
          >
            <UserCheck className="w-3.5 h-3.5" />
            Citizen Tracker
          </button>
          <button
            type="button"
            onClick={() => {
              setTab("token");
              setError(null);
            }}
            className={`py-3 flex items-center justify-center gap-1.5 border-b-2 cursor-pointer ${
              tab === "token"
                ? "border-sky-700 text-sky-900 bg-white"
                : "border-transparent text-slate-500 hover:text-slate-800"
            }`}
          >
            <KeyRound className="w-3.5 h-3.5" />
            SSO Bearer Token
          </button>
        </div>

        <div className="p-7">
          {error && (
            <div
              role="alert"
              className="mb-5 rounded-lg bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-800"
            >
              {error}
            </div>
          )}

          {tab === "staff" && (
            <form onSubmit={handleStaffLogin} className="space-y-4">
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1" htmlFor="username">
                  Staff Username
                </label>
                <input
                  id="username"
                  type="text"
                  required
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="student, officer, supervisor, or admin"
                  className="w-full rounded-lg border border-slate-300 px-3.5 py-2 text-sm focus:ring-2 focus:ring-sky-600 focus:border-sky-600 outline-none"
                />
              </div>
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1" htmlFor="password">
                  Password
                </label>
                <input
                  id="password"
                  type="password"
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Configured environment credential"
                  className="w-full rounded-lg border border-slate-300 px-3.5 py-2 text-sm focus:ring-2 focus:ring-sky-600 focus:border-sky-600 outline-none"
                />
              </div>
              <button
                type="submit"
                disabled={loading}
                className="w-full rounded-lg bg-sky-700 hover:bg-sky-800 text-white font-semibold py-2.5 text-sm transition disabled:opacity-50 cursor-pointer"
              >
                {loading ? "Signing in..." : "Sign In to Officer Command"}
              </button>

              {demoAvailable && (
                <div className="mt-4 pt-4 border-t border-slate-200 space-y-3">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-bold uppercase tracking-wider text-amber-800 bg-amber-100 px-2 py-0.5 rounded">
                      Demo Mode (Non-Production)
                    </span>
                    <span className="text-[11px] text-slate-500">Department Queue Preview</span>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs">
                    <select
                      value={demoRole}
                      onChange={(e) =>
                        setDemoRole(e.target.value as "officer" | "supervisor" | "admin")
                      }
                      className="rounded-lg border border-slate-300 px-2.5 py-2 bg-white"
                    >
                      <option value="officer">Department Officer</option>
                      <option value="supervisor">Department Supervisor</option>
                      <option value="admin">Global Admin / Unassigned</option>
                    </select>
                    {demoRole !== "admin" && (
                      <input
                        type="text"
                        list="demo-dept-options"
                        value={demoDept}
                        onChange={(e) => setDemoDept(e.target.value)}
                        placeholder="Department code (blank = all)"
                        className="rounded-lg border border-slate-300 px-2.5 py-2"
                      />
                    )}
                    <datalist id="demo-dept-options">
                      {demoDepts.map((d) => (
                        <option key={d.department_code} value={d.department_code}>
                          {d.department_name}
                        </option>
                      ))}
                    </datalist>
                  </div>
                  <button
                    type="button"
                    disabled={loading}
                    onClick={() => void handleDemoDepartmentLogin()}
                    className="w-full rounded-lg border border-amber-300 bg-amber-50 hover:bg-amber-100 text-amber-950 font-semibold py-2 text-xs cursor-pointer disabled:opacity-50"
                  >
                    Enter Department Dashboard (Demo)
                  </button>
                </div>
              )}
            </form>
          )}

          {tab === "citizen" && (
            <form onSubmit={handleCitizenLogin} className="space-y-4">
              {challengeNotice && (
                <div className="rounded-lg bg-emerald-50 border border-emerald-200 px-3.5 py-2.5 text-xs text-emerald-900">
                  {challengeNotice}
                </div>
              )}
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1" htmlFor="cid">
                  Complaint Reference ID
                </label>
                <input
                  id="cid"
                  type="text"
                  required
                  disabled={Boolean(challengeId)}
                  value={complaintId}
                  onChange={(e) => setComplaintId(e.target.value)}
                  placeholder="HF-2026-XXXXXXXX"
                  className="w-full rounded-lg border border-slate-300 px-3.5 py-2 text-sm font-mono uppercase focus:ring-2 focus:ring-sky-600 outline-none disabled:bg-slate-100"
                />
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1" htmlFor="ch">
                    Submission Channel
                  </label>
                  <select
                    id="ch"
                    disabled={Boolean(challengeId)}
                    value={channel}
                    onChange={(e) => setChannel(e.target.value as Channel)}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm bg-white focus:ring-2 focus:ring-sky-600 outline-none disabled:bg-slate-100"
                  >
                    <option value="telegram">Telegram</option>
                    <option value="whatsapp">WhatsApp</option>
                    <option value="web">Web</option>
                    <option value="api">API</option>
                  </select>
                </div>
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1" htmlFor="cref">
                    Channel User ID / Phone
                  </label>
                  <input
                    id="cref"
                    type="text"
                    required
                    disabled={Boolean(challengeId)}
                    value={channelRef}
                    onChange={(e) => setChannelRef(e.target.value)}
                    placeholder="e.g. 9198XXXXXXXX or Telegram ID"
                    className="w-full rounded-lg border border-slate-300 px-3.5 py-2 text-sm focus:ring-2 focus:ring-sky-600 outline-none disabled:bg-slate-100"
                  />
                </div>
              </div>
              {challengeId && (
                <div>
                  <label className="block text-sm font-medium text-slate-700 mb-1" htmlFor="otp">
                    One-Time Verification Code
                  </label>
                  <input
                    id="otp"
                    type="text"
                    inputMode="numeric"
                    required
                    value={verificationCode}
                    onChange={(e) => setVerificationCode(e.target.value)}
                    placeholder="6-digit code sent to your channel"
                    className="w-full rounded-lg border border-slate-300 px-3.5 py-2 text-sm font-mono tracking-widest focus:ring-2 focus:ring-emerald-600 outline-none"
                  />
                </div>
              )}
              <div className="flex flex-col gap-2">
                <button
                  type="submit"
                  disabled={loading}
                  className="w-full rounded-lg bg-emerald-700 hover:bg-emerald-800 text-white font-semibold py-2.5 text-sm transition disabled:opacity-50 cursor-pointer"
                >
                  {loading
                    ? "Processing..."
                    : challengeId
                      ? "Verify Code & Open Tracker"
                      : "Send Verification Code"}
                </button>
                {challengeId && (
                  <button
                    type="button"
                    disabled={loading}
                    onClick={() => {
                      setChallengeId(null);
                      setChallengeNotice(null);
                      setVerificationCode("");
                      setError(null);
                    }}
                    className="w-full rounded-lg border border-slate-300 bg-white hover:bg-slate-50 text-slate-700 font-medium py-2 text-xs cursor-pointer"
                  >
                    Use Another Grievance / Request New Code
                  </button>
                )}
              </div>
            </form>
          )}

          {tab === "token" && (
            <form onSubmit={handleBearerVerify} className="space-y-4">
              <div>
                <label className="block text-sm font-medium text-slate-700 mb-1" htmlFor="bearer">
                  Signed JWT Bearer Token
                </label>
                <textarea
                  id="bearer"
                  rows={3}
                  required
                  value={bearerInput}
                  onChange={(e) => setBearerInput(e.target.value)}
                  placeholder="Paste signed HS256 bearer token issued by auth provider..."
                  className="w-full rounded-lg border border-slate-300 px-3.5 py-2 text-xs font-mono focus:ring-2 focus:ring-sky-600 outline-none"
                />
              </div>
              <button
                type="submit"
                disabled={loading}
                className="w-full rounded-lg bg-slate-900 hover:bg-slate-800 text-white font-semibold py-2.5 text-sm transition disabled:opacity-50 cursor-pointer"
              >
                {loading ? "Validating Token..." : "Verify & Continue"}
              </button>
            </form>
          )}
        </div>
      </div>
    </main>
  );
}
