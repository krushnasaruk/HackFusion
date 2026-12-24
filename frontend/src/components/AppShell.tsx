"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { Bell, CheckCheck, WifiOff } from "lucide-react";
import { apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { humanize } from "@/lib/format";
import { NotificationItem, NotificationListResponse, Role } from "@/lib/types";

const CITIZEN_NAV = [
  { href: "/track", label: "My complaints" },
  { href: "/track/new", label: "Report a problem" },
  { href: "/track/preferences", label: "Alert settings" },
];
const OFFICER_NAV = [
  { href: "/dashboard", label: "Overview" },
  { href: "/dashboard/complaints", label: "Complaints" },
  { href: "/dashboard/incidents", label: "Incidents" },
];
const SUPERVISOR_NAV = [
  ...OFFICER_NAV,
  { href: "/dashboard/supervisor", label: "Departments" },
  { href: "/dashboard/observatory", label: "AI steps" },
];
const NAV: Record<Role, Array<{ href: string; label: string }>> = {
  student: CITIZEN_NAV,
  officer: OFFICER_NAV,
  supervisor: SUPERVISOR_NAV,
  admin: [...SUPERVISOR_NAV, { href: "/dashboard/admin", label: "Admin" }],
};

interface AppShellProps {
  children: React.ReactNode;
  allowedRoles: Role[];
  title: string;
  subtitle?: React.ReactNode;
  back?: { href: string; label: string };
  /** The page's one main action, beside the title. */
  action?: React.ReactNode;
  /** Anything else that belongs in the tinted band under the title. */
  lead?: React.ReactNode;
}

/** On a phone the tabs scroll sideways, so bring the current one into view. */
function showTab(tab: HTMLAnchorElement | null) {
  tab?.scrollIntoView({ block: "nearest", inline: "center" });
}

export function AppShell({
  children,
  allowedRoles,
  title,
  subtitle,
  back,
  action,
  lead,
}: AppShellProps) {
  const { session, ready, logout, realtimeConnected, eventSeq } = useAuth();
  const pathname = usePathname();
  const router = useRouter();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [notifications, setNotifications] = useState<NotificationItem[]>([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [markingId, setMarkingId] = useState<string | null>(null);
  const allowedRolesKey = allowedRoles.join(",");

  const loadNotifications = useCallback(async () => {
    if (!session?.accessToken) return;
    try {
      const res = await apiFetch<NotificationListResponse>("/notifications?limit=20", {
        token: session.accessToken,
        onUnauthorized: logout,
      });
      setNotifications(res.items);
      setUnreadCount(res.unread_count);
    } catch {
      // Non-fatal in shell header
    }
  }, [session?.accessToken, logout]);

  useEffect(() => {
    if (!ready) return;
    if (!session) {
      router.replace("/login");
      return;
    }
    const allowedSet = allowedRolesKey ? allowedRolesKey.split(",") : [];
    if (!allowedSet.includes(session.role)) {
      router.replace(session.role === "student" ? "/track" : "/dashboard");
      return;
    }
    void loadNotifications();
  }, [ready, session, allowedRolesKey, router, loadNotifications, eventSeq]);

  const markRead = async (notificationId: string) => {
    if (!session?.accessToken || markingId === notificationId) return;
    setMarkingId(notificationId);
    try {
      await apiFetch(`/notifications/${notificationId}/read`, {
        method: "POST",
        token: session.accessToken,
        onUnauthorized: logout,
      });
      await loadNotifications();
    } catch {
      // Ignore transient click error
    } finally {
      setMarkingId(null);
    }
  };

  if (!ready || !session || !allowedRoles.includes(session.role)) {
    return (
      <div className="flex min-h-[100dvh] items-center justify-center text-[18px] text-iron">
        Checking your sign-in
      </div>
    );
  }

  const isStaff = session.role !== "student";
  const nav = NAV[session.role];
  const activeHref = nav
    .filter((item) => pathname === item.href || pathname.startsWith(`${item.href}/`))
    .sort((a, b) => b.href.length - a.href.length)[0]?.href;

  return (
    <div className="flex min-h-[100dvh] flex-col">
      <a
        href="#main"
        className="sr-only bg-white px-4 py-3 focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:z-20"
      >
        Skip to content
      </a>
      <header className="z-10 border-b border-brand-100 bg-white lg:sticky lg:top-0">
        <div className="page-width flex flex-wrap items-center justify-between gap-x-3 md:gap-x-6 lg:h-[72px] lg:flex-nowrap">
          <Link href="/" className="py-4 text-2xl font-bold tracking-tight">
            TakrarSetu
          </Link>
          <nav
            aria-label="Main"
            className="order-last -mx-4 flex w-screen gap-6 overflow-x-auto px-4 md:-mx-12 md:px-12 lg:order-none lg:mx-0 lg:w-auto lg:gap-7 lg:self-stretch lg:px-0"
          >
            {nav.map((item) => {
              const active = item.href === activeHref;
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  ref={active ? showTab : undefined}
                  aria-current={active ? "page" : undefined}
                  className={`inline-flex min-h-12 shrink-0 items-center border-b-[3px] pt-[3px] text-[16px] -outline-offset-2 transition-colors duration-150 ${
                    active
                      ? "border-brand font-semibold"
                      : "border-transparent text-iron hover:text-[rgb(10,88,202)]"
                  }`}
                >
                  {item.label}
                </Link>
              );
            })}
          </nav>
          <div className="flex items-center gap-3 text-[16px] md:gap-5">
            <button
              type="button"
              onClick={() => setDrawerOpen((prev) => !prev)}
              aria-expanded={drawerOpen}
              aria-controls="alerts"
              className="inline-flex min-h-11 cursor-pointer items-center gap-2 font-medium hover:text-[rgb(10,88,202)]"
            >
              <Bell aria-hidden className="size-[18px]" />
              Alerts
              {unreadCount > 0 && (
                <span className="rounded-[4px] bg-brand px-1.5 text-[15px] font-semibold text-white tabular-nums">
                  {unreadCount}
                  <span className="sr-only"> unread</span>
                </span>
              )}
            </button>
            {isStaff && (
              <span className="hidden text-[15px] leading-5 text-iron xl:block">
                {session.actorId}
                <span className="block">
                  {humanize(session.role)}
                  {session.departmentCode && `, ${session.departmentCode.toUpperCase()}`}
                </span>
              </span>
            )}
            <button
              type="button"
              onClick={() => {
                logout();
                router.replace("/login");
              }}
              className="btn-nav min-h-11 px-4 whitespace-nowrap"
            >
              Sign out
            </button>
          </div>
        </div>

        {drawerOpen && (
          <section id="alerts" aria-label="Alerts" className="border-t border-brand-100">
            <div className="page-width py-6">
              <div className="flex items-baseline justify-between gap-4">
                <h2 className="text-[22px] font-bold tracking-tight">Alerts</h2>
                <button
                  type="button"
                  onClick={() => setDrawerOpen(false)}
                  className="text-link min-h-11 cursor-pointer"
                >
                  Close
                </button>
              </div>
              {notifications.length === 0 ? (
                <p className="text-[17px] text-iron">
                  No alerts yet. You see one here when something changes on a complaint.
                </p>
              ) : (
                <ul className="mt-2 max-h-[50dvh] divide-y divide-brand-100 overflow-y-auto">
                  {notifications.map((n) => (
                    <li
                      key={n.notification_id}
                      className="flex flex-wrap items-start justify-between gap-x-8 gap-y-2 py-4"
                    >
                      <div className="max-w-[75ch]">
                        <p className={n.read_at ? "font-medium" : "font-bold"}>{n.subject}</p>
                        <p className="mt-0.5 text-[16px] leading-6 text-iron">{n.body}</p>
                        {n.is_sensitive_redacted && (
                          <p className="mt-0.5 text-[15px] text-iron">
                            Some details are hidden to protect the citizen.
                          </p>
                        )}
                      </div>
                      {!n.read_at && (
                        <button
                          type="button"
                          disabled={markingId === n.notification_id}
                          onClick={() => void markRead(n.notification_id)}
                          className="text-link inline-flex min-h-11 cursor-pointer items-center gap-1.5 text-[16px]"
                        >
                          <CheckCheck aria-hidden className="size-[18px]" />
                          {markingId === n.notification_id ? "Saving" : "Mark as read"}
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </section>
        )}
      </header>

      {!realtimeConnected && (
        <p role="status" className="late-notice bg-brand-ink text-[16px] text-white">
          <span className="page-width flex items-center gap-2 py-2.5">
            <WifiOff aria-hidden className="size-[18px] shrink-0" />
            Reconnecting. New changes may show late.
          </span>
        </p>
      )}

      <main id="main" className="flex-1 pb-20">
        <div className="bg-brand-tint">
          <div className="page-width py-9 md:py-11">
            {back && (
              <Link href={back.href} className="text-link mb-3 inline-block py-1 text-[16px] font-medium">
                {back.label}
              </Link>
            )}
            <div className="flex flex-wrap items-end justify-between gap-x-16 gap-y-6">
              <div className="max-w-[1000px]">
                <h1 className="text-[34px] leading-[1.08] font-bold tracking-tight text-balance break-words md:text-[48px]">
                  {title}
                </h1>
                {subtitle && (
                  <p className="mt-3 max-w-[70ch] text-[18px] leading-[27px] text-iron">{subtitle}</p>
                )}
              </div>
              {action}
            </div>
            {lead && <div className="mt-8">{lead}</div>}
          </div>
        </div>
        <div className="page-width space-y-12 pt-9">{children}</div>
      </main>

      {!isStaff && (
        <footer className="bg-brand py-7 text-[16px] text-white">
          <p className="page-width">
            A hackathon prototype for Nanded district. It uses synthetic data and is not an official
            government service. In danger right now? Call 112.
          </p>
        </footer>
      )}
    </div>
  );
}
