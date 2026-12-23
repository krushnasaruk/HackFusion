"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { AppShell } from "@/components/AppShell";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import {
  CategoryListResponse,
  DepartmentItem,
  DepartmentListResponse,
  DepartmentOfficerItem,
  OfficerImportSummary,
  OfficerListResponse,
} from "@/lib/types";

interface MasterDataImportSummary {
  dry_run: boolean;
  source_version: string;
  valid: boolean;
  departments_created: number;
  departments_updated: number;
  categories_created: number;
  categories_updated: number;
  mappings_created: number;
  mappings_updated: number;
  errors: Array<{ dataset: string; row_number: number; field: string; message: string }>;
}

interface PolicyVersionItem {
  version: string;
  confidence_threshold: number;
  default_human_review: boolean;
  is_active: boolean;
  effective_at: string;
}

export default function AdminConsolePage() {
  const { session, logout } = useAuth();
  const [departments, setDepartments] = useState<DepartmentItem[]>([]);
  const [categories, setCategories] = useState<CategoryListResponse["items"]>([]);
  const [policyVersions, setPolicyVersions] = useState<PolicyVersionItem[]>([]);
  const [sourceVersion, setSourceVersion] = useState("2026.1.0");
  const [departmentsCsv, setDepartmentsCsv] = useState("");
  const [categoriesCsv, setCategoriesCsv] = useState("");
  const [mappingsCsv, setMappingsCsv] = useState("");
  const [officersCsv, setOfficersCsv] = useState("");
  const [officers, setOfficers] = useState<DepartmentOfficerItem[]>([]);
  const [officerImportSummary, setOfficerImportSummary] = useState<OfficerImportSummary | null>(null);
  const [importSummary, setImportSummary] = useState<MasterDataImportSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadMasterData = useCallback(async () => {
    if (!session?.accessToken) return;
    setLoading(true);
    setError(null);
    try {
      const [deptRes, catRes, policyRes, offRes] = await Promise.all([
        apiFetch<DepartmentListResponse>("/departments?include_inactive=true&limit=200", {
          token: session.accessToken,
          onUnauthorized: logout,
        }),
        apiFetch<CategoryListResponse>("/categories?include_inactive=true&limit=200", {
          token: session.accessToken,
          onUnauthorized: logout,
        }),
        apiFetch<{ items: PolicyVersionItem[] }>("/policy/versions?limit=10", {
          token: session.accessToken,
          onUnauthorized: logout,
        }),
        apiFetch<OfficerListResponse>("/staff/officers?include_inactive=true", {
          token: session.accessToken,
          onUnauthorized: logout,
        }).catch(() => ({ items: [], total: 0 })),
      ]);
      setOfficers(offRes.items);
      setDepartments(deptRes.items);
      setCategories(catRes.items);
      setPolicyVersions(policyRes.items);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to load master data.");
    } finally {
      setLoading(false);
    }
  }, [session?.accessToken, logout]);

  useEffect(() => {
    void loadMasterData();
  }, [loadMasterData]);

  const runCsvAction = async (dryRun: boolean) => {
    if (!session?.accessToken) return;
    setBusy(true);
    setError(null);
    setImportSummary(null);
    try {
      const endpoint = dryRun ? "/admin/master-data/validate" : "/admin/master-data/import";
      const res = await apiFetch<MasterDataImportSummary>(endpoint, {
        method: "POST",
        token: session.accessToken,
        onUnauthorized: logout,
        body: {
          source_version: sourceVersion.trim() || "2026.1.0",
          departments_csv: departmentsCsv,
          categories_csv: categoriesCsv,
          mappings_csv: mappingsCsv,
          dry_run: dryRun,
        },
      });
      setImportSummary(res);
      if (!dryRun && res.valid) {
        await loadMasterData();
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Master-data validation/import failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <AppShell
      allowedRoles={["admin"]}
      title="Admin Governance Console"
      subtitle="Manage authoritative departments, category mappings, policy SLAs, and AI execution observatory."
    >
      {error && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
          <div className="text-xs text-slate-500">Authoritative Departments</div>
          <div className="text-2xl font-bold text-slate-900 mt-1">{departments.length}</div>
        </div>
        <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm">
          <div className="text-xs text-slate-500">Active Categories</div>
          <div className="text-2xl font-bold text-slate-900 mt-1">{categories.length}</div>
        </div>
        <Link
          href="/dashboard/observatory"
          className="bg-slate-950 text-white rounded-xl border border-slate-800 p-4 shadow-sm hover:border-sky-500 transition flex flex-col justify-between"
        >
          <span className="text-xs text-sky-400 font-semibold uppercase">Observability</span>
          <span className="text-sm font-bold mt-1">Open AI Neural Network Observatory &rarr;</span>
        </Link>
      </div>

      {/* Departments & Categories Tables */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-3">
          <h3 className="font-semibold text-slate-900">Departments</h3>
          {loading ? (
            <p className="text-sm text-slate-500">Loading departments...</p>
          ) : departments.length === 0 ? (
            <p className="text-sm text-amber-700 bg-amber-50 border border-amber-200 rounded-lg p-3">
              No authoritative departments imported yet. Complaints remain in the unassigned/human-review queue until approved mappings are imported.
            </p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="border-b border-slate-200 text-slate-500">
                  <tr>
                    <th className="py-2 pr-3">Code</th>
                    <th className="py-2 pr-3">Name</th>
                    <th className="py-2 pr-3">Jurisdiction</th>
                    <th className="py-2">Active</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {departments.map((d) => (
                    <tr key={d.department_code}>
                      <td className="py-2 pr-3 font-mono font-semibold">{d.department_code}</td>
                      <td className="py-2 pr-3">{d.department_name}</td>
                      <td className="py-2 pr-3">{d.jurisdiction}</td>
                      <td className="py-2">{d.is_active ? "Yes" : "No"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-3">
          <h3 className="font-semibold text-slate-900">Grievance Categories</h3>
          {loading ? (
            <p className="text-sm text-slate-500">Loading categories...</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-xs text-left">
                <thead className="border-b border-slate-200 text-slate-500">
                  <tr>
                    <th className="py-2 pr-3">Code</th>
                    <th className="py-2 pr-3">Name</th>
                    <th className="py-2 pr-3">Sensitive</th>
                    <th className="py-2">Source</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {categories.map((c) => (
                    <tr key={`${c.category_code}-${c.subcategory_code ?? "root"}`}>
                      <td className="py-2 pr-3 font-mono font-semibold">{c.category_code}</td>
                      <td className="py-2 pr-3">{c.category_name}</td>
                      <td className="py-2 pr-3">{c.is_sensitive ? "Yes" : "No"}</td>
                      <td className="py-2">{c.is_temporary ? "Fallback" : "Authoritative"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>

      {/* Master Data CSV Validation & Import */}
      <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-4">
        <div>
          <h3 className="font-semibold text-slate-900">Master Data CSV Validation & Import</h3>
          <p className="text-xs text-slate-500 mt-0.5">
            Validate or atomically import approved Departments, Grievance Categories, and Category-to-Department Mappings.
          </p>
        </div>

        <div className="max-w-xs">
          <label className="block text-xs font-medium text-slate-700 mb-1">Source Version</label>
          <input
            type="text"
            value={sourceVersion}
            onChange={(e) => setSourceVersion(e.target.value)}
            className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
          />
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">Departments CSV</label>
            <textarea
              rows={5}
              value={departmentsCsv}
              onChange={(e) => setDepartmentsCsv(e.target.value)}
              placeholder="department_code,department_name,jurisdiction,is_active"
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs font-mono"
            />
          </div>
          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">Categories CSV</label>
            <textarea
              rows={5}
              value={categoriesCsv}
              onChange={(e) => setCategoriesCsv(e.target.value)}
              placeholder="category_code,category_name,subcategory_code,subcategory_name,department_code,is_sensitive,requires_identity_hiding,requires_human_review,auto_resolution_allowed,default_sla_days,is_active"
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs font-mono"
            />
          </div>
          <div>
            <label className="block text-xs font-medium text-slate-700 mb-1">Mappings CSV</label>
            <textarea
              rows={5}
              value={mappingsCsv}
              onChange={(e) => setMappingsCsv(e.target.value)}
              placeholder="category_code,department_code,priority,is_primary,is_active"
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs font-mono"
            />
          </div>
        </div>

        <div className="flex flex-wrap gap-3">
          <button
            type="button"
            disabled={busy}
            onClick={() => void runCsvAction(true)}
            className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            Dry-Run Validate
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void runCsvAction(false)}
            className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
          >
            Atomic Import
          </button>
        </div>

        {importSummary && (
          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs space-y-1">
            <div>
              Status:{" "}
              <span className="font-semibold">{importSummary.valid ? "VALID" : "INVALID"}</span> (
              {importSummary.dry_run ? "Dry-run" : "Imported"}) &bull; Departments:{" "}
              {importSummary.departments_created} created / {importSummary.departments_updated}{" "}
              updated, Categories: {importSummary.categories_created} created /{" "}
              {importSummary.categories_updated} updated, Mappings: {importSummary.mappings_created}{" "}
              created / {importSummary.mappings_updated} updated
            </div>
            {importSummary.errors.length > 0 && (
              <ul className="list-disc pl-5 text-rose-700">
                {importSummary.errors.map((errItem, idx) => (
                  <li key={idx}>
                    {errItem.dataset} row {errItem.row_number} ({errItem.field}): {errItem.message}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </section>

      <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-bold text-slate-900">
              Department Officer Directory ({officers.length})
            </h2>
            <p className="text-xs text-slate-500">
              Active/available eligibility, workload caps, and specializations (clearly labeled synthetic demo or approved master data).
            </p>
          </div>
          <button
            type="button"
            disabled={busy || !officersCsv.trim()}
            onClick={() => {
              if (!session?.accessToken) return;
              setBusy(true);
              setError(null);
              setOfficerImportSummary(null);
              void apiFetch<OfficerImportSummary>("/admin/officers/import-csv", {
                method: "POST",
                token: session.accessToken,
                body: { csv_text: officersCsv },
                onUnauthorized: logout,
              })
                .then(async (res) => {
                  setOfficerImportSummary(res);
                  await loadMasterData();
                })
                .catch((err) => {
                  setError(err instanceof ApiError ? err.message : "Officer CSV import failed.");
                })
                .finally(() => setBusy(false));
            }}
            className="rounded-lg bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-600 disabled:opacity-50"
          >
            Import Officers CSV
          </button>
        </div>

        <textarea
          rows={3}
          value={officersCsv}
          onChange={(e) => setOfficersCsv(e.target.value)}
          placeholder="Paste department_officers.csv contents (officer_id,display_name,department_code,jurisdiction,taluka,category_specializations,is_supervisor,is_active,is_available,max_active_workload,source_version)..."
          className="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs font-mono"
        />

        {officerImportSummary && (
          <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-900">
            Upserted {officerImportSummary.officers_upserted} officers (version:{" "}
            {officerImportSummary.source_version}).
          </div>
        )}

        {officers.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-200 text-slate-500">
                  <th className="py-2 pr-3">Officer ID</th>
                  <th className="py-2 pr-3">Name</th>
                  <th className="py-2 pr-3">Department</th>
                  <th className="py-2 pr-3">Capacity</th>
                  <th className="py-2 pr-3">Specializations</th>
                  <th className="py-2">State</th>
                </tr>
              </thead>
              <tbody>
                {officers.map((off) => (
                  <tr key={off.officer_id} className="border-b border-slate-100">
                    <td className="py-2 pr-3 font-mono font-semibold">{off.officer_id}</td>
                    <td className="py-2 pr-3">{off.display_name}</td>
                    <td className="py-2 pr-3 font-mono">{off.department_code}</td>
                    <td className="py-2 pr-3 tabular-nums">{off.max_active_workload}</td>
                    <td className="py-2 pr-3 text-slate-600">
                      {off.category_specializations.join(", ") || "All"}
                    </td>
                    <td className="py-2">
                      {off.is_active ? (off.is_available ? "Active / Available" : "Active / Busy") : "Inactive"}
                      {off.is_supervisor ? " (Supervisor)" : ""}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-3">
        <h2 className="text-sm font-bold text-slate-900">
          Deterministic Policy Versions &amp; Governance Rules
        </h2>
        {policyVersions.length === 0 ? (
          <p className="text-xs text-slate-500">No policy versions registered.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-200 text-slate-500">
                  <th className="py-2 pr-4">Version</th>
                  <th className="py-2 pr-4">Confidence Threshold</th>
                  <th className="py-2 pr-4">Default Human Review</th>
                  <th className="py-2 pr-4">Active</th>
                  <th className="py-2">Effective At</th>
                </tr>
              </thead>
              <tbody>
                {policyVersions.map((pv) => (
                  <tr key={pv.version} className="border-b border-slate-100">
                    <td className="py-2 pr-4 font-mono font-semibold">{pv.version}</td>
                    <td className="py-2 pr-4">{pv.confidence_threshold.toFixed(2)}</td>
                    <td className="py-2 pr-4">{pv.default_human_review ? "Required" : "Optional"}</td>
                    <td className="py-2 pr-4">{pv.is_active ? "Active" : "Archived"}</td>
                    <td className="py-2 text-slate-500">
                      {new Date(pv.effective_at).toLocaleString()}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </AppShell>
  );
}
