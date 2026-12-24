"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { Minus, Plus } from "lucide-react";
import { AppShell } from "@/components/AppShell";
import { MasterSelect } from "@/components/MasterSelect";
import {
  Disclosure,
  Facts,
  Field,
  KpiRow,
  KpiSkeleton,
  ListSkeleton,
  Notice,
  SectionTitle,
} from "@/components/ui";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDateTime, humanize, plural } from "@/lib/format";
import {
  ExecutionDetailResponse,
  ExecutionListResponse,
  ExecutionSummaryItem,
  ObservatoryNode,
  ObservatoryTopologyResponse,
} from "@/lib/types";

const NODE_WIDTH = 220;
const NODE_HEIGHT = 76;
const COLUMN = 290;
const ROW = 116;
const MARGIN = 24;

const LINE_STYLES = [
  { dash: undefined, label: "Next step" },
  { dash: "8 5", label: "Asks a model or searches past cases" },
  { dash: "2 5", label: "Alert, or a person decides" },
];
const RELATION_LINE: Record<string, number> = {
  model_invocation: 1,
  retrieval: 1,
  notification: 2,
  human_checkpoint: 2,
};

const HEALTH_LABEL: Record<string, string> = {
  healthy: "Working",
  degraded: "Has problems",
  idle: "Not used yet",
};

const runLabel = (run: ExecutionSummaryItem) =>
  `${formatDateTime(run.started_at)}, ${run.complaint_id ?? "suggestion before sending"}, ${plural(run.span_count, "step")}`;

const showValue = (value: unknown) =>
  typeof value === "object" && value !== null ? JSON.stringify(value) : String(value);

export default function AIObservatoryPage() {
  const { session, logout, eventSeq } = useAuth();
  const [topology, setTopology] = useState<ObservatoryTopologyResponse | null>(null);
  const [executions, setExecutions] = useState<ExecutionSummaryItem[]>([]);
  const [selectedExecutionId, setSelectedExecutionId] = useState<string>("");
  const [executionDetail, setExecutionDetail] = useState<ExecutionDetailResponse | null>(null);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [typeFilter, setTypeFilter] = useState("");
  const [zoom, setZoom] = useState(0.7);
  const [error, setError] = useState<string | null>(null);

  const loadObservatory = useCallback(async () => {
    if (!session?.accessToken) return;
    try {
      const [topoRes, execRes] = await Promise.all([
        apiFetch<ObservatoryTopologyResponse>("/observability/topology", {
          token: session.accessToken,
          onUnauthorized: logout,
        }),
        apiFetch<ExecutionListResponse>("/observability/executions?limit=25", {
          token: session.accessToken,
          onUnauthorized: logout,
        }),
      ]);
      setTopology(topoRes);
      setError(null);
      setExecutions(execRes.items);
      setSelectedExecutionId((current) => current || (execRes.items[0]?.execution_id ?? ""));
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "We could not load the AI steps. Please try again."
      );
    }
  }, [session?.accessToken, logout]);

  useEffect(() => {
    void loadObservatory();
  }, [loadObservatory, eventSeq]);

  useEffect(() => {
    if (!session?.accessToken || !selectedExecutionId) {
      setExecutionDetail(null);
      return;
    }
    let cancelled = false;
    void apiFetch<ExecutionDetailResponse>(
      `/observability/executions/${encodeURIComponent(selectedExecutionId)}`,
      { token: session.accessToken, onUnauthorized: logout }
    )
      .then((res) => {
        if (!cancelled) setExecutionDetail(res);
      })
      .catch(() => {
        if (!cancelled) setExecutionDetail(null);
      });
    return () => {
      cancelled = true;
    };
  }, [session?.accessToken, selectedExecutionId, logout]);

  const layout = useMemo(() => {
    const layers = new Map<number, ObservatoryNode[]>();
    for (const node of topology?.nodes ?? []) {
      layers.set(node.layer, [...(layers.get(node.layer) ?? []), node]);
    }
    const columns = [...layers.entries()].sort(([a], [b]) => a - b).map(([, group]) => group);
    const tallest = Math.max(1, ...columns.map((group) => group.length));
    // Top left corner of each box.
    const positions = new Map<string, { x: number; y: number }>();
    columns.forEach((group, column) =>
      group.forEach((node, row) =>
        positions.set(node.component_id, {
          x: MARGIN + column * COLUMN,
          y: MARGIN + ((tallest - group.length) * ROW) / 2 + row * ROW,
        }),
      ),
    );
    return {
      positions,
      width: 2 * MARGIN + (columns.length - 1) * COLUMN + NODE_WIDTH,
      height: 2 * MARGIN + (tallest - 1) * ROW + NODE_HEIGHT,
    };
  }, [topology]);

  const componentTypes = useMemo(
    () => [...new Set(topology?.nodes.map((n) => n.component_type))],
    [topology],
  );

  const matchingNodeIds = useMemo(() => {
    if (!topology) return new Set<string>();
    const q = searchQuery.trim().toLowerCase();
    return new Set(
      topology.nodes
        .filter((n) => {
          const matchesType = !typeFilter || n.component_type === typeFilter;
          const matchesQuery =
            !q ||
            n.label.toLowerCase().includes(q) ||
            n.component_id.toLowerCase().includes(q) ||
            n.purpose.toLowerCase().includes(q);
          return matchesType && matchesQuery;
        })
        .map((n) => n.component_id)
    );
  }, [topology, searchQuery, typeFilter]);

  const activeComponentSet = useMemo(
    () => new Set(executionDetail?.participating_components ?? []),
    [executionDetail]
  );
  const activeEdgeSet = useMemo(
    () => new Set(executionDetail?.active_edge_ids ?? []),
    [executionDetail]
  );

  const selectedNode = useMemo(
    () => topology?.nodes.find((n) => n.component_id === selectedNodeId) ?? null,
    [topology, selectedNodeId]
  );

  const selectedNodeSpans = useMemo(() => {
    if (!executionDetail || !selectedNodeId) return [];
    return executionDetail.spans.filter((s) => s.component_id === selectedNodeId);
  }, [executionDetail, selectedNodeId]);

  const nodeName = (id: string) =>
    topology?.nodes.find((n) => n.component_id === id)?.label ??
    humanize(id.replace(/^langgraph:/, ""));
  const names = (ids: string[], none: string) => ids.map(nodeName).join(", ") || none;

  return (
    <AppShell
      allowedRoles={["supervisor", "admin"]}
      title="AI steps"
      subtitle="Every step the system took on a complaint, so you can check why it suggested what it did."
    >
      {error && (
        <Notice tone="error" onRetry={topology ? undefined : () => void loadObservatory()}>
          {error}
        </Notice>
      )}

      {!topology ? (
        !error && (
          <>
            <KpiSkeleton count={4} />
            <ListSkeleton rows={6} label="Loading AI steps" />
          </>
        )
      ) : (
        <>
          <KpiRow
            label="Key figures"
            items={[
              { label: "Runs", value: topology.total_executions, note: "Times the system worked on a complaint" },
              {
                label: "Failed runs",
                value: topology.failed_executions,
                note:
                  topology.total_executions > 0
                    ? `${Math.round((topology.failed_executions / topology.total_executions) * 100)}% of all runs`
                    : "No runs yet",
                alarm: topology.failed_executions > 0,
              },
              { label: "Running now", value: topology.active_executions, note: "Not finished yet" },
              {
                label: "Tokens used",
                value: topology.token_telemetry_available
                  ? (
                      (topology.total_prompt_tokens ?? 0) + (topology.total_completion_tokens ?? 0)
                    ).toLocaleString("en-IN")
                  : "Not reported",
                note: `${topology.total_prompt_tokens ?? 0} read, ${topology.total_completion_tokens ?? 0} written.${
                  topology.cost_telemetry_available ? "" : " No cost is reported"
                }`,
              },
            ]}
          />

          <section>
            <SectionTitle>Map of the steps</SectionTitle>
            <div className="mt-5 grid items-end gap-5 md:grid-cols-2 xl:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)_minmax(0,1fr)_auto]">
              <Field id="run" label="Run to show">
                <select
                  id="run"
                  value={selectedExecutionId}
                  onChange={(e) => setSelectedExecutionId(e.target.value)}
                  className="input"
                >
                  <option value="">None</option>
                  {executions.map((run) => (
                    <option key={run.execution_id} value={run.execution_id}>
                      {runLabel(run)}
                    </option>
                  ))}
                </select>
              </Field>
              <Field id="findStep" label="Find a step">
                <input
                  id="findStep"
                  type="search"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  className="input"
                />
              </Field>
              <Field id="stepType" label="Kind of step">
                <MasterSelect
                  id="stepType"
                  empty="All"
                  options={componentTypes.map((type) => [type, humanize(type)])}
                  value={typeFilter}
                  onChange={setTypeFilter}
                />
              </Field>
              <div className="flex gap-2">
                <button
                  type="button"
                  aria-label="Zoom out"
                  disabled={zoom <= 0.4}
                  onClick={() => setZoom((z) => Math.max(0.4, Number((z - 0.15).toFixed(2))))}
                  className="btn btn-ghost px-3"
                >
                  <Minus aria-hidden className="size-5" />
                </button>
                <button
                  type="button"
                  aria-label="Zoom in"
                  disabled={zoom >= 1.45}
                  onClick={() => setZoom((z) => Math.min(1.45, Number((z + 0.15).toFixed(2))))}
                  className="btn btn-ghost px-3"
                >
                  <Plus aria-hidden className="size-5" />
                </button>
              </div>
            </div>

            <div
              className="mt-5 overflow-auto rounded-[4px] border border-brand-200 bg-brand-tint"
              tabIndex={0}
              role="region"
              aria-label="Map of the steps. Scroll to see all of it."
            >
              <svg
                width={layout.width * zoom}
                height={layout.height * zoom}
                viewBox={`0 0 ${layout.width} ${layout.height}`}
                className="mx-auto block max-w-none"
              >
                {topology.edges.map((edge) => {
                  const from = layout.positions.get(edge.source);
                  const to = layout.positions.get(edge.target);
                  if (!from || !to) return null;
                  const active = activeEdgeSet.has(edge.edge_id);
                  const shown = matchingNodeIds.has(edge.source) && matchingNodeIds.has(edge.target);
                  const forward = to.x >= from.x;
                  const x1 = from.x + (forward ? NODE_WIDTH : 0);
                  const x2 = to.x + (forward && to.x > from.x ? 0 : NODE_WIDTH);
                  const y1 = from.y + NODE_HEIGHT / 2;
                  const y2 = to.y + NODE_HEIGHT / 2;
                  // Boxes in the same column are joined by a curve that bends out to the right.
                  const bend = to.x === from.x ? x1 + 34 : (x1 + x2) / 2;
                  return (
                    <path
                      key={edge.edge_id}
                      d={`M ${x1} ${y1} C ${bend} ${y1}, ${bend} ${y2}, ${x2} ${y2}`}
                      fill="none"
                      className={active ? "stroke-brand" : "stroke-line"}
                      strokeWidth={active ? 4 : 1.5}
                      strokeDasharray={LINE_STYLES[RELATION_LINE[edge.relation_type] ?? 0].dash}
                      opacity={shown ? 1 : 0.15}
                    />
                  );
                })}
                {topology.nodes.map((node) => {
                  const at = layout.positions.get(node.component_id);
                  if (!at) return null;
                  const used = activeComponentSet.has(node.component_id);
                  const chosen = selectedNodeId === node.component_id;
                  const broken = node.health === "degraded";
                  const choose = () => setSelectedNodeId(node.component_id);
                  return (
                    <g
                      key={node.component_id}
                      role="button"
                      tabIndex={0}
                      aria-pressed={chosen}
                      aria-label={`${node.label}. ${HEALTH_LABEL[node.health] ?? humanize(node.health)}. ${
                        used ? "Used in this run." : "Not used in this run."
                      }`}
                      transform={`translate(${at.x}, ${at.y})`}
                      onClick={choose}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          choose();
                        }
                      }}
                      className="cursor-pointer"
                      opacity={matchingNodeIds.has(node.component_id) ? 1 : 0.25}
                    >
                      <rect
                        width={NODE_WIDTH}
                        height={NODE_HEIGHT}
                        rx={4}
                        className={`${chosen ? "fill-brand-ink" : used ? "fill-brand-pale" : "fill-white"} ${
                          broken ? "stroke-danger" : used || chosen ? "stroke-brand" : "stroke-line"
                        }`}
                        strokeWidth={used || chosen || broken ? 2.5 : 1}
                      />
                      <text
                        x={14}
                        y={31}
                        fontSize={16}
                        fontWeight={600}
                        className={chosen ? "fill-white" : "fill-brand-ink"}
                      >
                        {node.label.length > 25 ? `${node.label.slice(0, 24)}…` : node.label}
                      </text>
                      <text
                        x={14}
                        y={56}
                        fontSize={15}
                        className={chosen ? "fill-white" : broken ? "fill-danger" : "fill-iron"}
                      >
                        {HEALTH_LABEL[node.health] ?? humanize(node.health)}
                        {node.execution_count > 0 && `, ${plural(node.execution_count, "run")}`}
                      </text>
                    </g>
                  );
                })}
              </svg>
            </div>

            <ul className="mt-4 flex flex-wrap gap-x-8 gap-y-2 text-[16px] text-iron">
              <li className="flex items-center gap-2.5">
                <span aria-hidden className="h-5 w-8 rounded-[4px] border-2 border-brand bg-brand-pale" />
                Used in this run
              </li>
              {LINE_STYLES.map((line) => (
                <li key={line.label} className="flex items-center gap-2.5">
                  <svg aria-hidden width="36" height="4">
                    <line x2="36" y1="2" y2="2" strokeWidth="2" strokeDasharray={line.dash} className="stroke-line" />
                  </svg>
                  {line.label}
                </li>
              ))}
            </ul>
          </section>

          <div className="grid gap-x-16 gap-y-12 lg:grid-cols-2">
            <section>
              <SectionTitle>What happened in this run</SectionTitle>
              {!executionDetail ? (
                <p className="mt-3 text-[17px] text-iron">Choose a run above to see its steps.</p>
              ) : (
                <>
                  <p className="mt-2 text-[17px] leading-7">
                    {humanize(executionDetail.status)}.{" "}
                    {executionDetail.human_review_required === null
                      ? "The rules were not checked in this run."
                      : executionDetail.human_review_required
                        ? "The rules asked for a person to decide."
                        : "The rules did not ask for a person."}{" "}
                    {executionDetail.complaint_id && (
                      <Link
                        href={`/dashboard/complaints/${executionDetail.complaint_id}`}
                        className="text-link font-medium"
                      >
                        Open the complaint
                      </Link>
                    )}
                  </p>
                  <ol className="mt-3 divide-y divide-brand-100 border-y border-brand-100">
                    {executionDetail.spans.map((span) => (
                      <li key={span.event_id}>
                        <button
                          type="button"
                          onClick={() => setSelectedNodeId(span.component_id)}
                          aria-pressed={selectedNodeId === span.component_id}
                          className={`flex min-h-12 w-full cursor-pointer items-center justify-between gap-4 px-3 py-2.5 text-left text-[17px] ${
                            selectedNodeId === span.component_id
                              ? "bg-brand-100 font-semibold"
                              : "hover:bg-brand-tint"
                          }`}
                        >
                          {nodeName(span.component_id)}
                          <span className="shrink-0 text-[16px] font-normal text-iron tabular-nums">
                            {span.status === "failed"
                              ? "Failed"
                              : span.latency_ms !== null
                                ? `${span.latency_ms} ms`
                                : humanize(span.status)}
                          </span>
                        </button>
                      </li>
                    ))}
                  </ol>
                </>
              )}
            </section>

            <section aria-live="polite">
              {!selectedNode ? (
                <>
                  <SectionTitle>About a step</SectionTitle>
                  <p className="mt-3 text-[17px] leading-7 text-iron">
                    Choose a step in the map or the list to see what it does.
                  </p>
                </>
              ) : (
                <>
                  <SectionTitle>{selectedNode.label}</SectionTitle>
                  <p className="mt-2 mb-6 max-w-[65ch] text-[17px] leading-7">{selectedNode.purpose}</p>
                  <Facts
                    items={[
                      ["State", HEALTH_LABEL[selectedNode.health] ?? humanize(selectedNode.health)],
                      ["Runs", selectedNode.execution_count],
                      ["Failed", `${(selectedNode.error_rate * 100).toFixed(1)}%`],
                      [
                        "Usual time",
                        selectedNode.avg_latency_ms !== null
                          ? `${selectedNode.avg_latency_ms} ms`
                          : "Not measured",
                      ],
                      ["Runs on", selectedNode.provider ?? "This system"],
                      ...(selectedNode.model
                        ? ([["Model", selectedNode.model]] as Array<[string, string]>)
                        : []),
                    ]}
                  />
                  <dl className="mt-6 space-y-3 text-[17px] leading-6">
                    <div>
                      <dt className="text-[15px] text-iron">Gets work from</dt>
                      <dd>{names(selectedNode.upstream_ids, "Nothing, it is the first step")}</dd>
                    </div>
                    <div>
                      <dt className="text-[15px] text-iron">Passes work to</dt>
                      <dd>{names(selectedNode.downstream_ids, "Nothing, it is the last step")}</dd>
                    </div>
                  </dl>
                  <div className="mt-6 divide-y divide-brand-100 border-y border-brand-100">
                    {Object.keys(selectedNode.config_metadata).length > 0 && (
                      <Disclosure title="Settings">
                        <Values values={selectedNode.config_metadata} />
                      </Disclosure>
                    )}
                    {selectedNodeSpans.map((span) => (
                      <Disclosure
                        key={span.event_id}
                        title={`Result in this run: ${humanize(span.status).toLowerCase()}`}
                      >
                        {span.error_detail && <p className="mb-3 text-danger">{span.error_detail}</p>}
                        <Values values={span.output_summary} />
                      </Disclosure>
                    ))}
                  </div>
                </>
              )}
            </section>
          </div>
        </>
      )}
    </AppShell>
  );
}

function Values({ values }: { values: Record<string, unknown> }) {
  const entries = Object.entries(values);
  if (entries.length === 0) return <p className="text-[16px] text-iron">Nothing was recorded.</p>;
  return (
    <dl className="space-y-2.5 text-[16px] leading-6">
      {entries.map(([key, value]) => (
        <div key={key}>
          <dt className="text-[15px] text-iron">{humanize(key)}</dt>
          <dd className="break-words">{showValue(value)}</dd>
        </div>
      ))}
    </dl>
  );
}
