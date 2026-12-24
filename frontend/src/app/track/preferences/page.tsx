"use client";

import React, { useCallback, useEffect, useState } from "react";
import { AppShell } from "@/components/AppShell";
import { ListSkeleton, Notice } from "@/components/ui";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { Language, NotificationPreferences } from "@/lib/types";

const LANGUAGES: Array<[Language, string]> = [
  ["en", "English"],
  ["hi", "हिन्दी"],
  ["mr", "मराठी"],
];

export default function CitizenPreferencesPage() {
  const { session, logout } = useAuth();
  const [prefs, setPrefs] = useState<NotificationPreferences | null>(null);
  const [saving, setSaving] = useState(false);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadPrefs = useCallback(async () => {
    if (!session?.accessToken) return;
    try {
      const res = await apiFetch<NotificationPreferences>("/notifications/preferences", {
        token: session.accessToken,
        onUnauthorized: logout,
      });
      setPrefs(res);
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "We could not load your settings. Please try again.");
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
      setSavedNotice("Your settings are saved.");
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Your settings were not saved. Please try again.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <AppShell
      allowedRoles={["student"]}
      title="Alert settings"
      subtitle="Choose your language and where we tell you about changes."
    >
      {error && (
        <Notice tone="error" onRetry={prefs ? undefined : () => void loadPrefs()}>
          {error}
        </Notice>
      )}
      {savedNotice && <Notice tone="success">{savedNotice}</Notice>}

      {!prefs ? (
        !error && <ListSkeleton rows={3} label="Loading your settings" />
      ) : (
        <form onSubmit={handleSave} className="max-w-[680px] space-y-10 text-[18px]">
          <fieldset>
            <legend className="mb-3 text-[22px] font-bold tracking-tight">Language of alerts</legend>
            <div className="flex flex-wrap gap-3">
              {LANGUAGES.map(([code, label]) => (
                <label key={code} className="choice" lang={code}>
                  <input
                    type="radio"
                    name="language"
                    className="sr-only"
                    checked={prefs.preferred_language === code}
                    onChange={() => setPrefs({ ...prefs, preferred_language: code })}
                  />
                  {label}
                </label>
              ))}
            </div>
          </fieldset>

          <fieldset>
            <legend className="mb-1 text-[22px] font-bold tracking-tight">Where to tell you</legend>
            {(
              [
                ["in_app_enabled", "On this website", "Under Alerts, when you are signed in"],
                ["whatsapp_enabled", "On WhatsApp", "To the number you reported from, once WhatsApp is connected"],
              ] as const
            ).map(([key, label, hint]) => (
              <label key={key} className="flex min-h-14 cursor-pointer items-start gap-4 py-3">
                <input
                  type="checkbox"
                  className="mt-1 size-6 shrink-0 accent-brand"
                  checked={prefs[key]}
                  onChange={(e) => setPrefs({ ...prefs, [key]: e.target.checked })}
                />
                <span>
                  <span className="font-semibold">{label}</span>
                  <span className="block text-[16px] text-iron">{hint}</span>
                </span>
              </label>
            ))}
          </fieldset>

          <button type="submit" disabled={saving} className="btn btn-primary">
            {saving ? "Saving" : "Save settings"}
          </button>
        </form>
      )}
    </AppShell>
  );
}
