"use client";

import React, { useCallback, useEffect, useState } from "react";
import { AppShell } from "@/components/AppShell";
import { Field, KpiRow, KpiSkeleton, ListSkeleton, Notice, SectionTitle } from "@/components/ui";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDate, humanize, plural } from "@/lib/format";
import { CategoryListResponse, DepartmentItem, DepartmentListResponse } from "@/lib/types";

interface MasterDataImportSummary {
  dry_run: boolean;
  source_version: string;
  valid: boolean;
  departments_processed: number;
  categories_processed: number;
  mappings_processed: number;
  errors: Array<{ dataset: string; row_number: number; field: string; message: string }>;
}

interface PolicyVersionItem {
  version: string;
  configuration: { confidence_threshold?: number; default_human_review?: boolean };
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
  const [importSummary, setImportSummary] = useState<MasterDataImportSummary | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadMasterData = useCallback(async () => {
    if (!session?.accessToken) return;
    try {
      const [deptRes, catRes, policyRes] = await Promise.all([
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
      ]);
      setDepartments(deptRes.items);
      setCategories(catRes.items);
      setPolicyVersions(policyRes.items);
      setLoaded(true);
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "We could not load the lists. Please try again.");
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
        body: JSON.stringify({
          source_version: sourceVersion.trim() || "2026.1.0",
          departments_csv: departmentsCsv,
          categories_csv: categoriesCsv,
          mappings_csv: mappingsCsv,
          dry_run: dryRun,
        }),
      });
      setImportSummary(res);
      if (!dryRun && res.valid) {
        await loadMasterData();
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "The files could not be checked. Nothing was changed. Please try again.");
    } finally {
      setBusy(false);
    }
  };

  const activeDepartments = departments.filter((d) => d.is_active).length;
  const activeCategories = categories.filter((c) => c.is_active);
  const activePolicy = policyVersions.find((pv) => pv.is_active);
  const threshold = activePolicy?.configuration.confidence_threshold;
  const files = [
    {
      id: "departmentsCsv",
      label: "Departments",
      value: departmentsCsv,
      set: setDepartmentsCsv,
      columns: "department_code, department_name, jurisdiction, is_active",
    },
    {
      id: "categoriesCsv",
      label: "Types of problem",
      value: categoriesCsv,
      set: setCategoriesCsv,
      columns:
        "category_code, category_name, subcategory_code, subcategory_name, department_code, is_sensitive, requires_identity_hiding, requires_human_review, auto_resolution_allowed, default_sla_days, is_active",
    },
    {
      id: "mappingsCsv",
      label: "Which department gets which type",
      value: mappingsCsv,
      set: setMappingsCsv,
      columns: "category_code, department_code, priority, is_primary, is_active",
    },
  ];

  return (
    <AppShell
      allowedRoles={["admin"]}
      title="Admin"
      subtitle="The departments, types of problem and rules that every complaint follows."
    >
      {error && (
        <Notice tone="error" onRetry={loaded ? undefined : () => void loadMasterData()}>
          {error}
        </Notice>
      )}

      {!loaded ? (
        !error && (
          <>
            <KpiSkeleton count={4} />
            <ListSkeleton rows={6} label="Loading lists" />
          </>
        )
      ) : (
        <>
          <KpiRow
            label="Key figures"
            items={[
              { label: "Departments", value: activeDepartments, note: "Active and able to get complaints" },
              { label: "Types of problem", value: activeCategories.length, note: "Active types a citizen can choose" },
              {
                label: "Confidential types",
                value: activeCategories.filter((c) => c.is_sensitive).length,
                note: "Always decided by a person, identity protected",
              },
              {
                label: "AI confidence needed",
                value: threshold === undefined ? "Not set" : `${Math.round(threshold * 100)}%`,
                note: `Below this, a person must check.${activePolicy ? ` Rules version ${activePolicy.version}` : ""}`,
              },
            ]}
          />

          <div className="grid grid-cols-[minmax(0,1fr)] gap-x-16 gap-y-12 xl:grid-cols-2">
            <section>
              <SectionTitle>Departments</SectionTitle>
              {departments.length === 0 ? (
                <p className="mt-3 text-[17px] leading-7 text-iron">
                  No departments yet, so complaints wait for a person. Import the list below.
                </p>
              ) : (
                <div className="mt-3 max-h-[560px] overflow-auto" tabIndex={0} role="region" aria-label="Departments">
                  <table className="data-table min-w-[520px]">
                    <thead>
                      <tr>
                        <th scope="col">Code</th>
                        <th scope="col">Name</th>
                        <th scope="col">Area</th>
                        <th scope="col">Active</th>
                      </tr>
                    </thead>
                    <tbody>
                      {departments.map((d) => (
                        <tr key={d.department_code}>
                          <td className="tabular-nums">{d.department_code.toUpperCase()}</td>
                          <td className="font-semibold">{d.department_name}</td>
                          <td>{d.jurisdiction}</td>
                          <td>{d.is_active ? "Yes" : "No"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            <section>
              <SectionTitle>Types of problem</SectionTitle>
              {categories.length === 0 ? (
                <p className="mt-3 text-[17px] leading-7 text-iron">No types yet. Import the list below.</p>
              ) : (
                <div className="mt-3 max-h-[560px] overflow-auto" tabIndex={0} role="region" aria-label="Types of problem">
                  <table className="data-table min-w-[560px]">
                    <thead>
                      <tr>
                        <th scope="col">Code</th>
                        <th scope="col">Name</th>
                        <th scope="col">Target</th>
                        <th scope="col">Confidential</th>
                      </tr>
                    </thead>
                    <tbody>
                      {categories.map((c) => (
                        <tr key={`${c.category_code}-${c.subcategory_code ?? "root"}`}>
                          <td className="tabular-nums">{c.category_code.toUpperCase()}</td>
                          <td className="font-semibold">
                            {c.category_name}
                            {c.is_temporary && (
                              <span className="block font-normal text-iron">Temporary, not official</span>
                            )}
                          </td>
                          <td className="whitespace-nowrap">
                            {c.default_sla_days ? plural(c.default_sla_days, "day") : "Not set"}
                          </td>
                          <td>{c.is_sensitive ? "Yes" : "No"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </div>

          <section>
            <SectionTitle>Update the lists</SectionTitle>
            <p className="mt-1.5 max-w-[75ch] text-[17px] leading-7 text-iron">
              Paste the approved CSV files. Checking changes nothing. Importing saves everything, or
              nothing if one row is wrong.
            </p>
            <form
              className="mt-6 space-y-6"
              onSubmit={(e) => {
                e.preventDefault();
                void runCsvAction(true);
              }}
            >
              <Field id="sourceVersion" label="Version name" className="max-w-[320px]">
                <input
                  id="sourceVersion"
                  type="text"
                  value={sourceVersion}
                  onChange={(e) => setSourceVersion(e.target.value)}
                  className="input"
                />
              </Field>
              <div className="grid gap-6 lg:grid-cols-3">
                {files.map((file) => (
                  <div key={file.id} className="flex flex-col">
                    <label htmlFor={file.id} className="mb-1.5 block text-[17px] font-semibold">
                      {file.label}
                    </label>
                    <textarea
                      id={file.id}
                      rows={6}
                      spellCheck={false}
                      aria-describedby={`${file.id}-columns`}
                      value={file.value}
                      onChange={(e) => file.set(e.target.value)}
                      className="input text-[16px]"
                    />
                    <p id={`${file.id}-columns`} className="mt-2 text-[15px] leading-[21px] break-words text-iron">
                      Columns: {file.columns}
                    </p>
                  </div>
                ))}
              </div>
              <div className="flex flex-wrap gap-3">
                <button type="submit" disabled={busy} className="btn btn-primary">
                  {busy ? "Working" : "Check the files"}
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void runCsvAction(false)}
                  className="btn btn-ghost"
                >
                  Import
                </button>
              </div>
            </form>

            {importSummary && (
              <div className="mt-6 space-y-3">
                <Notice tone={importSummary.valid ? "success" : "error"}>
                  {!importSummary.valid
                    ? `${plural(importSummary.errors.length, "problem")} found. Nothing was saved.`
                    : importSummary.dry_run
                      ? "The files are fine. You can import them."
                      : "The lists were imported."}{" "}
                  {plural(importSummary.departments_processed, "department")},{" "}
                  {plural(importSummary.categories_processed, "type")},{" "}
                  {plural(importSummary.mappings_processed, "link")}.
                </Notice>
                {importSummary.errors.length > 0 && (
                  <ul className="list-disc space-y-1 pl-5 text-[16px]">
                    {importSummary.errors.map((item, idx) => (
                      <li key={idx}>
                        {humanize(item.dataset)}, row {item.row_number}, {item.field}: {item.message}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </section>

          <section>
            <SectionTitle>Rules versions</SectionTitle>
            {policyVersions.length === 0 ? (
              <p className="mt-3 text-[17px] text-iron">No rules have been saved yet.</p>
            ) : (
              <div className="mt-3 overflow-x-auto" tabIndex={0} role="region" aria-label="Rules versions">
                <table className="data-table min-w-[640px]">
                  <thead>
                    <tr>
                      <th scope="col">Version</th>
                      <th scope="col">AI confidence needed</th>
                      <th scope="col">A person reviews</th>
                      <th scope="col">In use</th>
                      <th scope="col">From</th>
                    </tr>
                  </thead>
                  <tbody>
                    {policyVersions.map(({ version, configuration, is_active, effective_at }) => (
                      <tr key={version}>
                        <td className="font-semibold tabular-nums">{version}</td>
                        <td>
                          {configuration.confidence_threshold === undefined
                            ? "Not set"
                            : `${Math.round(configuration.confidence_threshold * 100)}%`}
                        </td>
                        <td>{configuration.default_human_review ? "Always" : "Only when needed"}</td>
                        <td>{is_active ? "Yes" : "No"}</td>
                        <td className="whitespace-nowrap">{formatDate(effective_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </AppShell>
  );
}
