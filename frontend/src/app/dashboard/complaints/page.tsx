"use client";

import React, { Suspense, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { LockKeyhole, TriangleAlert } from "lucide-react";
import { AppShell } from "@/components/AppShell";
import { RiskBadge, StatusBadge } from "@/components/StatusBadge";
import { MasterSelect } from "@/components/MasterSelect";
import { Field, ListSkeleton, Notice } from "@/components/ui";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { STAFF_STATUS, formatDate, plural, shortCategory } from "@/lib/format";
import { useMasterLists } from "@/lib/masterLists";
import { Channel, ComplaintStatus, StaffComplaintListItem } from "@/lib/types";

const STATUS_CHOICES: ComplaintStatus[] = [
  "awaiting_review",
  "under_review",
  "clarification_requested",
  "resolution_proposed",
  "resolved",
  "reopened",
  "closed",
];

export default function ComplaintManagementPage() {
  return (
    <Suspense>
      <ComplaintQueue />
    </Suspense>
  );
}

function ComplaintQueue() {
  const params = useSearchParams();
  // A new address (for example the menu link) starts the filters again.
  return <ComplaintList key={params.toString()} params={params} />;
}

function ComplaintList({ params }: { params: URLSearchParams }) {
  const { session, logout, eventSeq } = useAuth();
  const { departments, categories, departmentName, categoryName } = useMasterLists();
  const [items, setItems] = useState<StaffComplaintListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const latestRequest = useRef(0);

  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState(params.get("status") ?? "");
  const [channelFilter, setChannelFilter] = useState<Channel | "">("");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [departmentFilter, setDepartmentFilter] = useState("");
  const [urgencyFilter, setUrgencyFilter] = useState("");
  const [slaFilter, setSlaFilter] = useState(params.get("target") ?? "");
  const [humanReviewOnly, setHumanReviewOnly] = useState(params.get("review") === "1");

  const filtered = Boolean(
    search.trim() ||
      statusFilter ||
      channelFilter ||
      categoryFilter ||
      departmentFilter ||
      urgencyFilter ||
      slaFilter ||
      humanReviewOnly,
  );
  const clearFilters = () => {
    setSearch("");
    setStatusFilter("");
    setChannelFilter("");
    setCategoryFilter("");
    setDepartmentFilter("");
    setUrgencyFilter("");
    setSlaFilter("");
    setHumanReviewOnly(false);
  };

  const fetchComplaints = useCallback(async () => {
    if (!session?.accessToken) return;
    const request = ++latestRequest.current;
    const query = new URLSearchParams({ limit: "100" });
    if (search.trim()) query.set("search", search.trim());
    if (statusFilter) query.set("status", statusFilter);
    if (channelFilter) query.set("originating_channel", channelFilter);
    if (categoryFilter) query.set("category_code", categoryFilter);
    if (departmentFilter) query.set("department_code", departmentFilter);
    if (urgencyFilter) query.set("urgency", urgencyFilter);
    if (slaFilter) query.set("sla_state", slaFilter);
    if (humanReviewOnly) query.set("requires_human_review", "true");

    try {
      const res = await apiFetch<{ items: StaffComplaintListItem[] }>(
        `/staff/complaints?${query.toString()}`,
        {
          token: session.accessToken,
          onUnauthorized: logout,
        },
      );
      if (request !== latestRequest.current) return;
      setItems(res.items);
      setError(null);
    } catch (err) {
      if (request !== latestRequest.current) return;
      setError(err instanceof ApiError ? err.message : "We could not load the complaints. Please try again.");
    }
  }, [
    session?.accessToken,
    logout,
    search,
    statusFilter,
    channelFilter,
    categoryFilter,
    departmentFilter,
    urgencyFilter,
    slaFilter,
    humanReviewOnly,
  ]);

  useEffect(() => {
    void fetchComplaints();
  }, [fetchComplaints, eventSeq]);

  return (
    <AppShell
      allowedRoles={["officer", "supervisor", "admin"]}
      title="Complaints"
      subtitle={session?.departmentCode ? "Complaints that belong to your department." : undefined}
      lead={
        <form
          role="search"
          onSubmit={(e) => e.preventDefault()}
          className="grid items-end gap-x-5 gap-y-5 sm:grid-cols-2 lg:grid-cols-4"
        >
          <Field id="search" label="Search">
            <input
              id="search"
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Number, words or place"
              className="input"
            />
          </Field>
          <Field id="status" label="Status">
            <MasterSelect
              id="status"
              empty="All"
              options={STATUS_CHOICES.map((value) => [value, STAFF_STATUS[value]])}
              value={statusFilter}
              onChange={setStatusFilter}
            />
          </Field>
          <Field id="target" label="Target time">
            <MasterSelect
              id="target"
              empty="All"
              options={[
                ["overdue", "Overdue"],
                ["high_risk", "Likely to be late"],
              ]}
              value={slaFilter}
              onChange={setSlaFilter}
            />
          </Field>
          <Field id="urgency" label="Urgency">
            <MasterSelect
              id="urgency"
              empty="All"
              options={[
                ["low", "Low"],
                ["normal", "Normal"],
                ["high", "High"],
                ["urgent", "Urgent"],
              ]}
              value={urgencyFilter}
              onChange={setUrgencyFilter}
            />
          </Field>
          <Field id="category" label="Type">
            <MasterSelect
              id="category"
              empty="All"
              options={categories.map((c) => [c.category_code, shortCategory(c.category_name)])}
              value={categoryFilter}
              onChange={setCategoryFilter}
            />
          </Field>
          {!session?.departmentCode && (
            <Field id="department" label="Department">
              <MasterSelect
                id="department"
                empty="All"
                options={departments.map((d) => [d.department_code, d.department_name])}
                value={departmentFilter}
                onChange={setDepartmentFilter}
              />
            </Field>
          )}
          <Field id="channel" label="Sent from">
            <MasterSelect
              id="channel"
              empty="All"
              options={[
                ["whatsapp", "WhatsApp"],
                ["web", "Website"],
                ["telegram", "Telegram"],
              ]}
              value={channelFilter}
              onChange={(value) => setChannelFilter(value as Channel | "")}
            />
          </Field>
          <label className="flex min-h-12 cursor-pointer items-center gap-3 text-[17px]">
            <input
              type="checkbox"
              className="size-6 shrink-0 accent-brand"
              checked={humanReviewOnly}
              onChange={(e) => setHumanReviewOnly(e.target.checked)}
            />
            Needs a person to decide
          </label>
        </form>
      }
    >
      {error && (
        <Notice tone="error" onRetry={() => void fetchComplaints()}>
          {error}
        </Notice>
      )}

      {!items ? (
        !error && <ListSkeleton rows={6} label="Loading complaints" />
      ) : (
        <section>
          <div className="flex flex-wrap items-center justify-between gap-4">
            <h2 role="status" className="text-[26px] leading-8 font-bold tracking-tight">
              {items.length === 100 ? "Newest 100 complaints" : plural(items.length, "complaint")}
            </h2>
            {filtered && (
              <button
                type="button"
                onClick={clearFilters}
                className="text-link min-h-11 cursor-pointer font-medium"
              >
                Clear filters
              </button>
            )}
          </div>

          {items.length === 0 ? (
            <p className="mt-3 max-w-[60ch] text-[18px] leading-7 text-iron">
              {filtered
                ? "Nothing matches these filters. Clear them to see every complaint."
                : "No complaints yet. New ones appear here as citizens report them."}
            </p>
          ) : (
            <div className="mt-4 overflow-x-auto" tabIndex={0} role="region" aria-label="Complaints">
              <table className="data-table min-w-[1040px]">
                <thead>
                  <tr>
                    <th scope="col">Complaint</th>
                    <th scope="col">Department</th>
                    <th scope="col">Status</th>
                    <th scope="col">Target</th>
                    <th scope="col">Late risk</th>
                    <th scope="col">Sent</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((row) => (
                    <tr key={row.complaint_id}>
                      <td>
                        <Link
                          href={`/dashboard/complaints/${row.complaint_id}`}
                          className="text-[17px] font-semibold underline-offset-4 hover:underline"
                        >
                          {categoryName(row.category_code, row.category_label)}
                        </Link>
                        <div className="text-iron">
                          {row.location}, <span className="tabular-nums">{row.complaint_id}</span>
                        </div>
                        <div className="mt-1 md:hidden">
                          <StatusBadge value={row.status} />
                        </div>
                        {row.is_sensitive && (
                          <div className="mt-1 inline-flex items-center gap-1.5">
                            <LockKeyhole aria-hidden className="size-4 text-brand" />
                            Confidential
                          </div>
                        )}
                        {row.incident_id && <div className="mt-1">Part of an incident</div>}
                      </td>
                      <td>{departmentName(row.assigned_department_code) ?? "None yet"}</td>
                      <td>
                        <StatusBadge value={row.status} />
                      </td>
                      <td className="whitespace-nowrap">
                        {row.is_already_overdue ? (
                          <span className="inline-flex items-center gap-1.5 font-semibold text-danger">
                            <TriangleAlert aria-hidden className="size-[18px]" />
                            Overdue
                          </span>
                        ) : row.status === "resolved" || row.status === "closed" ? (
                          "Finished"
                        ) : (
                          "On time"
                        )}
                      </td>
                      <td>
                        <RiskBadge value={row.sla_risk_level} />
                      </td>
                      <td className="whitespace-nowrap">{formatDate(row.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}
    </AppShell>
  );
}
