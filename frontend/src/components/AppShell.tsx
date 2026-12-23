"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Activity,
  Bell,
  CheckCheck,
  Database,
  FilePlus2,
  FileSearch,
  Layers,
  LayoutDashboard,
  LogOut,
  Network,
  ShieldCheck,
  SlidersHorizontal,
} from "lucide-react";
import { apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { NotificationItem, NotificationListResponse, Role } from "@/lib/types";

interface AppShellProps {
  children: React.ReactNode;
  allowedRoles: Role[];
  title: string;
  subtitle?: string;
}

export function AppShell({ children, allowedRoles, title, subtitle }: AppShellProps) {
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
      <div className="min-h-screen flex items-center justify-center bg-slate-100 text-sm text-slate-600">
        Verifying role-based access...
      </div>
    );
  }

  const isStaff = session.role !== "student";
  const isSupervisor = session.role === "supervisor" || session.role === "admin";
  const isAdmin = session.role === "admin";

  const navItems = isStaff
    ? [
        { href: "/dashboard", label: "Overview", icon: LayoutDashboard },
        { href: "/dashboard/complaints", label: "Complaints", icon: FileSearch },
        { href: "/dashboard/incidents", label: "Incidents", icon: Layers },
        ...(isSupervisor
          ? [
              { href: "/dashboard/supervisor", label: "Supervisor & Ops", icon: ShieldCheck },
              { href: "/dashboard/observatory", label: "AI Observatory", icon: Network },
            ]
          : []),
        ...(isAdmin ? [{ href: "/dashboard/admin", label: "Admin Console", icon: Database }] : []),
      ]
    : [
        { href: "/track", label: "My Grievances", icon: FileSearch },
        { href: "/track/new", label: "Submit Grievance", icon: FilePlus2 },
        { href: "/track/preferences", label: "Notification Prefs", icon: SlidersHorizontal },
      ];

  return (
    <div className="min-h-screen flex flex-col lg:flex-row bg-slate-100">
      <aside className="w-full lg:w-64 bg-slate-950 text-slate-100 flex-shrink-0 flex flex-col justify-between border-b lg:border-b-0 lg:border-r border-slate-800">
        <div>
          <div className="px-5 py-5 border-b border-slate-800 flex items-center justify-between lg:block">
            <div>
              <p className="text-xs font-semibold uppercase tracking-widest text-sky-400">
                HackFusion Portal
              </p>
              <h2 className="text-lg font-bold tracking-tight text-white mt-0.5">
                {isStaff ? "Grievance Command" : "Citizen Tracker"}
              </h2>
            </div>
            <span className="lg:hidden text-xs px-2 py-1 rounded bg-slate-800 text-slate-200 uppercase">
              {session.role}
            </span>
          </div>

          <nav className="p-3 flex lg:flex-col gap-1 overflow-x-auto">
            {navItems.map((item) => {
              const Icon = item.icon;
              const active =
                pathname === item.href ||
                (item.href !== "/dashboard" &&
                  item.href !== "/track" &&
                  pathname.startsWith(item.href));
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={`flex items-center gap-2.5 px-3 py-2.5 rounded-lg text-sm font-medium whitespace-nowrap transition ${
                    active
                      ? "bg-sky-600 text-white shadow-sm"
                      : "text-slate-300 hover:bg-slate-900 hover:text-white"
                  }`}
                >
                  <Icon className="w-4 h-4 shrink-0" />
                  <span>{item.label}</span>
                </Link>
              );
            })}
          </nav>
        </div>

        <div className="hidden lg:block p-4 border-t border-slate-800 text-xs space-y-3">
          <div className="rounded-lg bg-slate-900 p-3 space-y-1">
            <div className="text-slate-400">Authenticated Identity</div>
            <div className="font-semibold text-white truncate">{session.actorId}</div>
            <div className="flex items-center gap-2">
              <span className="px-2 py-0.5 rounded bg-sky-900/70 text-sky-300 uppercase font-semibold text-[11px]">
                {session.role}
              </span>
              {session.departmentCode && (
                <span className="px-2 py-0.5 rounded bg-slate-800 text-slate-300 text-[11px]">
                  {session.departmentCode}
                </span>
              )}
              {session.actorId.startsWith("DEMO-") && (
                <span className="px-2 py-0.5 rounded bg-amber-900/80 text-amber-200 font-semibold text-[11px]">
                  DEMO
                </span>
              )}
            </div>
          </div>

          <button
            onClick={() => {
              logout();
              router.replace("/login");
            }}
            className="w-full flex items-center justify-center gap-2 px-3 py-2 rounded-lg bg-slate-900 hover:bg-rose-950/60 text-slate-300 hover:text-rose-200 border border-slate-800 transition cursor-pointer"
          >
            <LogOut className="w-4 h-4" />
            <span>Sign Out</span>
          </button>
        </div>
      </aside>

      <div className="flex-1 flex flex-col min-w-0">
        <header className="bg-white border-b border-slate-200 px-6 py-4 flex flex-wrap items-center justify-between gap-4">
          <div>
            <h1 className="text-xl font-bold text-slate-900 tracking-tight">{title}</h1>
            {subtitle && <p className="text-sm text-slate-500 mt-0.5">{subtitle}</p>}
          </div>

          <div className="flex items-center gap-3">
            <div
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-medium border ${
                realtimeConnected
                  ? "bg-emerald-50 text-emerald-800 border-emerald-200"
                  : "bg-amber-50 text-amber-800 border-amber-200"
              }`}
              title="Real-time SSE channel status"
            >
              <Activity className="w-3.5 h-3.5" />
              <span>{realtimeConnected ? "Live Stream Active" : "Reconnecting"}</span>
            </div>

            <button
              onClick={() => setDrawerOpen((prev) => !prev)}
              className="relative inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-slate-300 bg-white hover:bg-slate-50 text-sm font-medium text-slate-700 cursor-pointer"
              aria-label="Open notifications"
            >
              <Bell className="w-4 h-4" />
              <span>Alerts</span>
              {unreadCount > 0 && (
                <span className="ml-0.5 px-1.5 py-0.2 rounded-full bg-rose-600 text-white text-xs font-bold tabular-nums">
                  {unreadCount}
                </span>
              )}
            </button>

            <button
              onClick={() => {
                logout();
                router.replace("/login");
              }}
              className="lg:hidden inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-300 text-xs font-medium text-slate-700 cursor-pointer"
            >
              <LogOut className="w-3.5 h-3.5" />
              <span>Exit</span>
            </button>
          </div>
        </header>

        {drawerOpen && (
          <div className="bg-white border-b border-slate-200 px-6 py-4 shadow-inner">
            <div className="flex items-center justify-between mb-3">
              <h3 className="text-sm font-semibold text-slate-800">
                Privacy-Filtered Notification Inbox
              </h3>
              <button
                onClick={() => setDrawerOpen(false)}
                className="text-xs text-slate-500 hover:text-slate-800 cursor-pointer"
              >
                Close
              </button>
            </div>
            {notifications.length === 0 ? (
              <p className="text-sm text-slate-500">No notifications recorded yet.</p>
            ) : (
              <ul className="divide-y divide-slate-100 max-h-64 overflow-y-auto">
                {notifications.map((n) => (
                  <li key={n.notification_id} className="py-2.5 flex items-start justify-between gap-4">
                    <div className="space-y-0.5">
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-semibold text-slate-900">{n.subject}</span>
                        <span className="text-[11px] px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 uppercase">
                          {n.recipient_channel}
                        </span>
                        {n.is_sensitive_redacted && (
                          <span className="text-[11px] px-1.5 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200">
                            Protected Mask
                          </span>
                        )}
                      </div>
                      <p className="text-xs text-slate-600">{n.body}</p>
                    </div>
                    {!n.read_at && (
                      <button
                        type="button"
                        disabled={markingId === n.notification_id}
                        onClick={() => void markRead(n.notification_id)}
                        className="inline-flex items-center gap-1 text-xs font-medium text-sky-700 hover:text-sky-900 disabled:opacity-60 shrink-0 cursor-pointer"
                      >
                        <CheckCheck className="w-3.5 h-3.5" />
                        {markingId === n.notification_id ? "Marking..." : "Mark read"}
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}

        <main className="flex-1 p-6 max-w-7xl w-full mx-auto space-y-6">{children}</main>
      </div>
    </div>
  );
}
