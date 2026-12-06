"use client";

import React, { useCallback, useEffect, useState } from "react";
import { AppShell } from "@/components/AppShell";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { Language, NotificationPreferences } from "@/lib/types";

export default function CitizenPreferencesPage() {
  const { session, logout } = useAuth();
  const [prefs, setPrefs] = useState<NotificationPreferences | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadPrefs = useCallback(async () => {
    if (!session?.accessToken) return;
    setLoading(true);
    try {
      const res = await apiFetch<NotificationPreferences>("/notifications/preferences", {
        token: session.accessToken,
        onUnauthorized: logout,
      });
      setPrefs(res);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load preferences.");
    } finally {
      setLoading(false);
    }
  }, [session?.accessToken, logout]);

  useEffect(() => {
    void loadPrefs();
  }, [loadPrefs]);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!session?.accessToken || !prefs || saving) return;
    setSaving(true);
    setError(null);
    setSavedNotice(null);
    try {
      const updated = await apiFetch<NotificationPreferences>("/notifications/preferences", {
        method: "PUT",
        token: session.accessToken,
        body: {
          preferred_language: prefs.preferred_language,
          in_app_enabled: prefs.in_app_enabled,
          telegram_enabled: prefs.telegram_enabled,
          whatsapp_enabled: prefs.whatsapp_enabled,
          email_enabled: prefs.email_enabled,
          sms_enabled: prefs.sms_enabled,
        },
        onUnauthorized: logout,
      });
      setPrefs(updated);
      setSavedNotice("Notification preferences updated.");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to save preferences.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <AppShell
      allowedRoles={["student"]}
      title="Notification Preferences"
      subtitle="Choose your preferred notification channels and language for privacy-safe grievance updates."
    >
      {error && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}
      {savedNotice && (
        <div className="rounded-lg bg-emerald-50 border border-emerald-200 px-4 py-3 text-sm text-emerald-800">
          {savedNotice}
        </div>
      )}

      {loading && !prefs ? (
        <div className="bg-white rounded-xl border border-slate-200 p-6 text-sm text-slate-500 max-w-xl">
          Loading preferences...
        </div>
      ) : prefs ? (
        <form
          onSubmit={handleSave}
          className="bg-white rounded-xl border border-slate-200 p-6 shadow-sm max-w-xl space-y-4 text-sm"
        >
          <div>
            <label className="block font-medium text-slate-700 mb-1" htmlFor="lang">
              Notification Language
            </label>
            <select
              id="lang"
              value={prefs.preferred_language}
              onChange={(e) =>
                setPrefs({ ...prefs, preferred_language: e.target.value as Language })
              }
              className="w-full rounded-lg border border-slate-300 px-3 py-2 bg-white"
            >
              <option value="en">English (en)</option>
              <option value="hi">Hindi (hi)</option>
              <option value="mr">Marathi (mr)</option>
            </select>
          </div>

          <div className="space-y-2.5">
            {[
              { key: "in_app_enabled" as const, label: "Web Portal In-App Notifications" },
              { key: "telegram_enabled" as const, label: "Telegram Status Alerts" },
              { key: "whatsapp_enabled" as const, label: "WhatsApp Approved Template Alerts" },
            ].map((item) => (
              <label key={item.key} className="flex items-center gap-2.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={prefs[item.key]}
                  onChange={(e) => setPrefs({ ...prefs, [item.key]: e.target.checked })}
                />
                <span>{item.label}</span>
              </label>
            ))}
          </div>

          <button
            type="submit"
            disabled={saving}
            className="px-5 py-2.5 rounded-lg bg-sky-700 hover:bg-sky-800 text-white font-semibold cursor-pointer disabled:opacity-50"
          >
            {saving ? "Saving..." : "Save Preferences"}
          </button>
        </form>
      ) : null}
    </AppShell>
  );
}
