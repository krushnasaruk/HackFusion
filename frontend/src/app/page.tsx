"use client";

import React from "react";
import Link from "next/link";
import { ArrowRight, Bot, Cpu, ShieldCheck, Users } from "lucide-react";
import { useAuth } from "@/lib/auth";

export default function HomePage() {
  const { session, ready } = useAuth();

  const portalHref =
    session?.role === "student" ? "/track" : session ? "/dashboard" : "/login";
  const portalLabel = session ? "Continue to Active Portal" : "Sign In to Portal";

  return (
    <main className="min-h-screen bg-slate-50 text-slate-900">
      <header className="border-b border-slate-200 bg-white">
        <div className="max-w-6xl mx-auto px-6 py-4 flex items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="h-9 w-9 rounded-lg bg-slate-900 text-white flex items-center justify-center font-bold text-sm">
              HF
            </div>
            <div>
              <div className="font-bold text-slate-900 leading-tight">HackFusion</div>
              <div className="text-xs text-slate-500">
                Institutional Grievance Redressal &amp; AI Operations
              </div>
            </div>
          </div>
          <div className="flex items-center gap-3">
            <Link
              href="/track/new"
              className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
            >
              Submit Grievance
            </Link>
            <Link
              href={ready ? portalHref : "/login"}
              className="rounded-lg bg-slate-900 px-4 py-2 text-xs font-semibold text-white hover:bg-slate-800 inline-flex items-center gap-1.5"
            >
              {ready ? portalLabel : "Sign In"}
              <ArrowRight className="w-3.5 h-3.5" />
            </Link>
          </div>
        </div>
      </header>

      <section className="max-w-6xl mx-auto px-6 py-12 space-y-10">
        <div className="max-w-3xl space-y-4">
          <span className="inline-flex items-center rounded-full bg-sky-50 border border-sky-200 px-3 py-1 text-xs font-semibold text-sky-800">
            AI Recommends &rarr; Deterministic Policy Evaluates &rarr; Authorized Staff Executes
          </span>
          <h1 className="text-3xl sm:text-4xl font-bold tracking-tight text-slate-950">
            Transparent, Auditable Grievance Redressal from Intake to Citizen Confirmation
          </h1>
          <p className="text-base text-slate-600 leading-relaxed">
            HackFusion unifies multilingual Telegram and Web intake, LangGraph grievance
            intelligence, deterministic policy routing, department-isolated officer and supervisor
            workflows, and mandatory citizen resolution confirmation.
          </p>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
          <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-sm space-y-2">
            <Bot className="w-5 h-5 text-sky-700" />
            <h2 className="text-sm font-bold text-slate-900">Telegram &amp; Web Intake</h2>
            <p className="text-xs text-slate-600 leading-relaxed">
              Citizens submit grievances in English, Hindi, or Marathi via Telegram or the Web
              portal using one shared backend workflow.
            </p>
          </div>

          <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-sm space-y-2">
            <ShieldCheck className="w-5 h-5 text-emerald-700" />
            <h2 className="text-sm font-bold text-slate-900">Deterministic Policy Engine</h2>
            <p className="text-xs text-slate-600 leading-relaxed">
              Sensitive complaints require human review, AI never auto-rejects, and closure requires
              verified citizen confirmation or dispute handling.
            </p>
          </div>

          <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-sm space-y-2">
            <Users className="w-5 h-5 text-indigo-700" />
            <h2 className="text-sm font-bold text-slate-900">Officer &amp; Supervisor Queues</h2>
            <p className="text-xs text-slate-600 leading-relaxed">
              Department-scoped officers investigate, request clarification, record notes, and
              propose resolutions while supervisors monitor SLAs and escalations.
            </p>
          </div>

          <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-sm space-y-2">
            <Cpu className="w-5 h-5 text-violet-700" />
            <h2 className="text-sm font-bold text-slate-900">AI Operations Observatory</h2>
            <p className="text-xs text-slate-600 leading-relaxed">
              Inspect correlated LangGraph, model, policy, and workflow execution spans with
              redacted telemetry and replay timelines.
            </p>
          </div>
        </div>
      </section>
    </main>
  );
}
