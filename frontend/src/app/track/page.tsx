"use client";

import React, { useCallback, useEffect, useState } from "react";
import Image from "next/image";
import Link from "next/link";
import { AppShell } from "@/components/AppShell";
import { ListSkeleton, Notice } from "@/components/ui";
import { Progress } from "@/components/Progress";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { citizenProgress, formatDate, plural, shortCategory } from "@/lib/format";
import { CitizenComplaintSummary } from "@/lib/types";

export default function CitizenTrackingListPage() {
  const { session, logout, eventSeq } = useAuth();
  const [items, setItems] = useState<CitizenComplaintSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadComplaints = useCallback(async () => {
    if (!session?.accessToken) return;
    setError(null);
    try {
      const res = await apiFetch<{ items: CitizenComplaintSummary[] }>("/citizen/complaints", {
        token: session.accessToken,
        onUnauthorized: logout,
      });
      setItems(res.items);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "We could not load your complaints. Please try again.");
    }
  }, [session?.accessToken, logout]);

  useEffect(() => {
    void loadComplaints();
  }, [loadComplaints, eventSeq]);

  const waiting = items?.filter((item) => citizenProgress(item.status).needsAnswer).length ?? 0;
  const title =
    waiting > 0
      ? `${plural(waiting, "complaint needs", "complaints need")} your answer`
      : "My complaints";

  return (
    <AppShell
      allowedRoles={["student"]}
      title={title}
      subtitle="See where each complaint stands and what happens next."
      action={
        items && items.length > 0 ? (
          <Link href="/track/new" className="btn btn-primary">
            Report a problem
          </Link>
        ) : undefined
      }
    >
      {error && (
        <Notice tone="error" onRetry={() => void loadComplaints()}>
          {error}
        </Notice>
      )}

      {!items ? (
        !error && <ListSkeleton label="Loading your complaints" />
      ) : items.length === 0 ? (
        <section className="grid items-center gap-x-16 gap-y-8 lg:grid-cols-2">
          <Image
            src="/portal/field-road.jpg"
            alt="A dirt road beside green fields and power lines"
            width={1500}
            height={800}
            sizes="(min-width: 1024px) 50vw, 100vw"
            className="rounded-[4px]"
          />
          <div>
            <h2 className="text-[32px] leading-9 font-bold tracking-tight">No complaints yet</h2>
            <p className="mt-3 max-w-[50ch] text-[18px] leading-7 text-iron">
              Tell us what is broken and where. You will see every step here, from the first reading
              to the fix.
            </p>
            <Link href="/track/new" className="btn btn-primary mt-7">
              Start your report now
            </Link>
          </div>
        </section>
      ) : (
        <ul className="divide-y divide-brand-200">
          {items.map((item) => {
            const progress = citizenProgress(item.status);
            return (
              <li
                key={item.complaint_id}
                className="grid gap-x-16 gap-y-6 py-8 first:pt-0 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]"
              >
                <div>
                  <h2 className="text-[24px] leading-8 font-bold tracking-tight">
                    <Link
                      href={`/track/${item.complaint_id}`}
                      className="underline-offset-4 hover:underline"
                    >
                      {shortCategory(item.category_label)}
                    </Link>
                  </h2>
                  <p className="mt-1.5 text-[17px] leading-6">{item.location}</p>
                  <p className="mt-1.5 text-[16px] text-iron tabular-nums">
                    {item.complaint_id}, sent {formatDate(item.created_at)}
                  </p>
                </div>
                <div>
                  <Progress status={item.status} />
                  <p className="mt-4 text-[17px] leading-6">{progress.next}</p>
                  <Link
                    href={`/track/${item.complaint_id}`}
                    className={progress.needsAnswer ? "btn btn-primary mt-4" : "text-link mt-2 inline-block py-2 font-medium"}
                  >
                    {progress.needsAnswer ? "Answer now" : "See details"}
                    <span className="sr-only"> for {item.complaint_id}</span>
                  </Link>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </AppShell>
  );
}
