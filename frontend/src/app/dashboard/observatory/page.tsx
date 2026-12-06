"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { AppShell } from "@/components/AppShell";
import { ApiError, apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import {
  ExecutionDetailResponse,
  ExecutionListResponse,
  ExecutionSummaryItem,
  ObservatoryNode,
  ObservatoryTopologyResponse,
} from "@/lib/types";

const RELATION_STYLES: Record<string, { stroke: string; dash?: string; label: string }> = {
  workflow_transition: { stroke: "#38bdf8", label: "Workflow Transition" },
  model_invocation: { stroke: "#a78bfa", dash: "5 4", label: "Model / Embedding Call" },
  retrieval: { stroke: "#34d399", dash: "2 3", label: "Vector Retrieval" },
  policy_evaluation: { stroke: "#fbbf24", label: "Policy Evaluation" },
  service_call: { stroke: "#60a5fa", label: "Service Call" },
  notification: { stroke: "#f472b6", dash: "6 3", label: "Notification" },
  human_checkpoint: { stroke: "#fb7185", dash: "3 3", label: "Human Checkpoint" },
};

function healthBadgeClass(health: string): string {
  if (health === "healthy") return "bg-emerald-500/20 text-emerald-300 border-emerald-500/40";
  if (health === "degraded") return "bg-rose-500/20 text-rose-300 border-rose-500/40";
  return "bg-slate-700/60 text-slate-300 border-slate-600";
}

function nodeRingColor(health: string, isActiveInTrace: boolean): string {
  if (isActiveInTrace) return "#38bdf8";
  if (health === "degraded") return "#f43f5e";
  if (health === "healthy") return "#10b981";
  return "#64748b";
}

export default function AIObservatoryPage() {
  const { session, logout, eventSeq } = useAuth();
  const [topology, setTopology] = useState<ObservatoryTopologyResponse | null>(null);
  const [executions, setExecutions] = useState<ExecutionSummaryItem[]>([]);
  const [selectedExecutionId, setSelectedExecutionId] = useState<string>("");
  const [executionDetail, setExecutionDetail] = useState<ExecutionDetailResponse | null>(null);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [typeFilter, setTypeFilter] = useState<string>("all");
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [dragging, setDragging] = useState<{ x: number; y: number } | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadObservatory = useCallback(async () => {
    if (!session?.accessToken) return;
    setLoading(true);
    setError(null);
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
      setExecutions(execRes.items);
      if (execRes.items.length > 0 && !selectedExecutionId) {
        setSelectedExecutionId(execRes.items[0].execution_id);
      }
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Unable to load AI Operations & Neural Network Observatory."
      );
    } finally {
      setLoading(false);
    }
  }, [session?.accessToken, logout, selectedExecutionId]);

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

  const nodePositions = useMemo(() => {
    const pos = new Map<string, { x: number; y: number }>();
    if (!topology) return pos;
    const byLayer = new Map<number, ObservatoryNode[]>();
    for (const node of topology.nodes) {
      const arr = byLayer.get(node.layer) ?? [];
      arr.push(node);
      byLayer.set(node.layer, arr);
    }
    const layers = Array.from(byLayer.keys()).sort((a, b) => a - b);
    const colSpacing = 210;
    const rowSpacing = 125;
    layers.forEach((layer, colIdx) => {
      const group = byLayer.get(layer) ?? [];
      const startY = Math.max(80, 320 - ((group.length - 1) * rowSpacing) / 2);
      group.forEach((node, rowIdx) => {
        pos.set(node.component_id, {
          x: 110 + colIdx * colSpacing,
          y: startY + rowIdx * rowSpacing,
        });
      });
    });
    return pos;
  }, [topology]);

  const componentTypes = useMemo(() => {
    if (!topology) return ["all"];
    const unique = Array.from(new Set(topology.nodes.map((n) => n.component_type)));
    return ["all", ...unique];
  }, [topology]);

  const matchingNodeIds = useMemo(() => {
    if (!topology) return new Set<string>();
    const q = searchQuery.trim().toLowerCase();
    return new Set(
      topology.nodes
        .filter((n) => {
          const matchesType = typeFilter === "all" || n.component_type === typeFilter;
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

  return (
    <AppShell
      allowedRoles={["supervisor", "admin"]}
      title="AI Operations & Neural Network Observatory"
      subtitle="Live topology, LangGraph trace correlation, deterministic policy gates, and historical execution replay."
    >
      {error && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}

      {/* System Observability Metrics Bar */}
      {topology && (
        <div className="grid grid-cols-2 md:grid-cols-6 gap-3">
          <div className="bg-slate-950 text-slate-100 rounded-xl border border-slate-800 p-3.5">
            <div className="text-[11px] uppercase tracking-wider text-slate-400">Total Runs</div>
            <div className="text-2xl font-bold mt-1">{topology.total_executions}</div>
          </div>
          <div className="bg-slate-950 text-slate-100 rounded-xl border border-slate-800 p-3.5">
            <div className="text-[11px] uppercase tracking-wider text-slate-400">Active</div>
            <div className="text-2xl font-bold text-sky-400 mt-1">{topology.active_executions}</div>
          </div>
          <div className="bg-slate-950 text-slate-100 rounded-xl border border-slate-800 p-3.5">
            <div className="text-[11px] uppercase tracking-wider text-slate-400">Completed</div>
            <div className="text-2xl font-bold text-emerald-400 mt-1">
              {topology.completed_executions}
            </div>
          </div>
          <div className="bg-slate-950 text-slate-100 rounded-xl border border-slate-800 p-3.5">
            <div className="text-[11px] uppercase tracking-wider text-slate-400">Failed</div>
            <div className="text-2xl font-bold text-rose-400 mt-1">{topology.failed_executions}</div>
          </div>
          <div className="bg-slate-950 text-slate-100 rounded-xl border border-slate-800 p-3.5">
            <div className="text-[11px] uppercase tracking-wider text-slate-400">Tokens</div>
            <div className="text-sm font-semibold text-slate-200 mt-2">
              {topology.token_telemetry_available
                ? `${topology.total_prompt_tokens ?? 0} in / ${topology.total_completion_tokens ?? 0} out`
                : "Unavailable (mock/no provider usage)"}
            </div>
          </div>
          <div className="bg-slate-950 text-slate-100 rounded-xl border border-slate-800 p-3.5">
            <div className="text-[11px] uppercase tracking-wider text-slate-400">Cost</div>
            <div className="text-sm font-semibold text-slate-400 mt-2">
              {topology.cost_telemetry_available ? "Reported" : "Not reported by provider"}
            </div>
          </div>
        </div>
      )}

      {/* Controls & Execution Selector */}
      <div className="bg-slate-900 text-slate-100 rounded-xl border border-slate-800 p-4 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search nodes..."
            className="rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500"
          />
          <select
            value={typeFilter}
            onChange={(e) => setTypeFilter(e.target.value)}
            className="rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-xs text-slate-100"
          >
            {componentTypes.map((t) => (
              <option key={t} value={t}>
                Type: {t}
              </option>
            ))}
          </select>
          <select
            value={selectedExecutionId}
            onChange={(e) => setSelectedExecutionId(e.target.value)}
            className="rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-xs text-slate-100 max-w-xs"
          >
            <option value="">-- Select execution trace --</option>
            {executions.map((ex) => (
              <option key={ex.execution_id} value={ex.execution_id}>
                {ex.complaint_id ? `${ex.complaint_id} • ` : ""}
                {ex.execution_id.slice(0, 14)} ({ex.status}, {ex.span_count} spans)
              </option>
            ))}
          </select>
        </div>

        <div className="flex items-center gap-2 text-xs">
          <button
            type="button"
            onClick={() => setZoom((z) => Math.min(2, Number((z + 0.15).toFixed(2))))}
            className="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700"
          >
            +
          </button>
          <button
            type="button"
            onClick={() => setZoom((z) => Math.max(0.5, Number((z - 0.15).toFixed(2))))}
            className="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700"
          >
            -
          </button>
          <button
            type="button"
            onClick={() => {
              setZoom(1);
              setPan({ x: 0, y: 0 });
            }}
            className="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700"
          >
            Reset
          </button>
          <button
            type="button"
            onClick={() => void loadObservatory()}
            className="px-3 py-1 rounded bg-sky-600 hover:bg-sky-500 text-white font-medium"
          >
            Refresh
          </button>
        </div>
      </div>

      {/* Main Workspace: Interactive Graph + Side Inspection Panel */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
        <div className="xl:col-span-2 bg-slate-950 rounded-xl border border-slate-800 overflow-hidden relative min-h-[540px]">
          {loading && !topology ? (
            <div className="h-[540px] flex items-center justify-center text-sm text-slate-400">
              Loading neural network topology...
            </div>
          ) : (
            <svg
              className="w-full h-[540px] cursor-grab active:cursor-grabbing select-none"
              onMouseDown={(e) => setDragging({ x: e.clientX - pan.x, y: e.clientY - pan.y })}
              onMouseMove={(e) => {
                if (dragging) setPan({ x: e.clientX - dragging.x, y: e.clientY - dragging.y });
              }}
              onMouseUp={() => setDragging(null)}
              onMouseLeave={() => setDragging(null)}
            >
              <defs>
                <pattern id="obs-grid" width="32" height="32" patternUnits="userSpaceOnUse">
                  <path d="M 32 0 L 0 0 0 32" fill="none" stroke="#0f172a" strokeWidth="1" />
                </pattern>
              </defs>
              <rect width="100%" height="100%" fill="url(#obs-grid)" />

              <g transform={`translate(${pan.x}, ${pan.y}) scale(${zoom})`}>
                {/* Edges */}
                {topology?.edges.map((edge) => {
                  const src = nodePositions.get(edge.source);
                  const dst = nodePositions.get(edge.target);
                  if (!src || !dst) return null;
                  const style = RELATION_STYLES[edge.relation_type] ?? {
                    stroke: "#475569",
                    label: edge.relation_type,
                  };
                  const isActive = activeEdgeSet.has(edge.edge_id);
                  const visible =
                    matchingNodeIds.has(edge.source) && matchingNodeIds.has(edge.target);
                  const midX = (src.x + dst.x) / 2;
                  const pathD = `M ${src.x} ${src.y} C ${midX} ${src.y}, ${midX} ${dst.y}, ${dst.x} ${dst.y}`;

                  return (
                    <g key={edge.edge_id} opacity={visible ? (isActive ? 1 : 0.45) : 0.12}>
                      <path
                        d={pathD}
                        fill="none"
                        stroke={style.stroke}
                        strokeWidth={isActive ? 2.8 : 1.4}
                        strokeDasharray={isActive ? "8 6" : style.dash}
                      >
                        {isActive && (
                          <animate
                            attributeName="stroke-dashoffset"
                            from="28"
                            to="0"
                            dur="1.4s"
                            repeatCount="indefinite"
                          />
                        )}
                      </path>
                    </g>
                  );
                })}

                {/* Nodes */}
                {topology?.nodes.map((node) => {
                  const pt = nodePositions.get(node.component_id);
                  if (!pt) return null;
                  const isVisible = matchingNodeIds.has(node.component_id);
                  const isActive = activeComponentSet.has(node.component_id);
                  const isSelected = selectedNodeId === node.component_id;
                  const ring = nodeRingColor(node.health, isActive);

                  return (
                    <g
                      key={node.component_id}
                      transform={`translate(${pt.x}, ${pt.y})`}
                      onClick={(e) => {
                        e.stopPropagation();
                        setSelectedNodeId(node.component_id);
                      }}
                      className="cursor-pointer"
                      opacity={isVisible ? 1 : 0.18}
                    >
                      <rect
                        x={-78}
                        y={-30}
                        width={156}
                        height={60}
                        rx={12}
                        fill={isSelected ? "#1e293b" : "#0f172a"}
                        stroke={isSelected ? "#f8fafc" : ring}
                        strokeWidth={isSelected || isActive ? 2.2 : 1.2}
                      />
                      <circle cx={-62} cy={-12} r={4.5} fill={ring} />
                      <text
                        x={-52}
                        y={-9}
                        fill="#e2e8f0"
                        fontSize="11"
                        fontWeight="600"
                      >
                        {node.label.length > 20 ? `${node.label.slice(0, 19)}…` : node.label}
                      </text>
                      <text x={-64} y={8} fill="#94a3b8" fontSize="9.5">
                        {node.component_type} • runs: {node.execution_count}
                      </text>
                      <text x={-64} y={21} fill="#64748b" fontSize="9">
                        {node.avg_latency_ms !== null ? `${node.avg_latency_ms} ms` : "no latency"}
                      </text>
                    </g>
                  );
                })}
              </g>
            </svg>
          )}

          {/* Legend */}
          <div className="px-4 py-2.5 bg-slate-900/90 border-t border-slate-800 flex flex-wrap gap-3 text-[11px] text-slate-300">
            {Object.entries(RELATION_STYLES).map(([k, v]) => (
              <span key={k} className="inline-flex items-center gap-1.5">
                <span className="w-3 h-0.5 inline-block" style={{ backgroundColor: v.stroke }} />
                {v.label}
              </span>
            ))}
          </div>
        </div>

        {/* Side Inspection Panel */}
        <div className="bg-slate-950 text-slate-100 rounded-xl border border-slate-800 p-4 space-y-4 overflow-y-auto max-h-[600px]">
          {selectedNode ? (
            <div className="space-y-3">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <p className="text-[11px] uppercase tracking-wider text-sky-400">
                    {selectedNode.component_type}
                  </p>
                  <h3 className="text-base font-bold text-white">{selectedNode.label}</h3>
                  <p className="text-xs font-mono text-slate-400">{selectedNode.component_id}</p>
                </div>
                <span
                  className={`text-[11px] px-2 py-0.5 rounded border ${healthBadgeClass(
                    selectedNode.health
                  )}`}
                >
                  {selectedNode.health}
                </span>
              </div>

              <p className="text-xs text-slate-300">{selectedNode.purpose}</p>

              <div className="grid grid-cols-2 gap-2 text-xs bg-slate-900 rounded-lg p-3 border border-slate-800">
                <div>
                  <span className="text-slate-400">Provider:</span>{" "}
                  <span className="text-slate-100">{selectedNode.provider ?? "internal"}</span>
                </div>
                <div>
                  <span className="text-slate-400">Model:</span>{" "}
                  <span className="text-slate-100">{selectedNode.model ?? "—"}</span>
                </div>
                <div>
                  <span className="text-slate-400">Executions:</span>{" "}
                  <span className="text-slate-100">{selectedNode.execution_count}</span>
                </div>
                <div>
                  <span className="text-slate-400">Avg Latency:</span>{" "}
                  <span className="text-slate-100">
                    {selectedNode.avg_latency_ms !== null
                      ? `${selectedNode.avg_latency_ms} ms`
                      : "Unavailable"}
                  </span>
                </div>
                <div>
                  <span className="text-slate-400">Error Rate:</span>{" "}
                  <span className="text-slate-100">
                    {(selectedNode.error_rate * 100).toFixed(1)}%
                  </span>
                </div>
                <div>
                  <span className="text-slate-400">Last Status:</span>{" "}
                  <span className="text-slate-100">{selectedNode.last_status ?? "Never run"}</span>
                </div>
              </div>

              <div className="text-xs space-y-1">
                <div className="font-semibold text-slate-300">Connections</div>
                <div className="text-slate-400">
                  Upstream:{" "}
                  <span className="text-slate-200">
                    {selectedNode.upstream_ids.join(", ") || "Entry node"}
                  </span>
                </div>
                <div className="text-slate-400">
                  Downstream:{" "}
                  <span className="text-slate-200">
                    {selectedNode.downstream_ids.join(", ") || "Terminal node"}
                  </span>
                </div>
              </div>

              {Object.keys(selectedNode.config_metadata).length > 0 && (
                <div className="text-xs space-y-1">
                  <div className="font-semibold text-slate-300">Safe Configuration</div>
                  <pre className="bg-slate-900 border border-slate-800 rounded p-2 text-[11px] overflow-x-auto text-slate-300">
                    {JSON.stringify(selectedNode.config_metadata, null, 2)}
                  </pre>
                </div>
              )}

              {selectedNodeSpans.length > 0 && (
                <div className="text-xs space-y-1.5">
                  <div className="font-semibold text-slate-300">
                    Spans in Selected Execution ({selectedNodeSpans.length})
                  </div>
                  {selectedNodeSpans.map((sp) => (
                    <div
                      key={sp.event_id}
                      className="bg-slate-900 border border-slate-800 rounded p-2 space-y-1"
                    >
                      <div className="flex justify-between text-[11px]">
                        <span className="font-mono text-sky-300">{sp.event_type}</span>
                        <span>{sp.status}</span>
                      </div>
                      <pre className="text-[10px] text-slate-400 overflow-x-auto">
                        {JSON.stringify(sp.output_summary, null, 2)}
                      </pre>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ) : (
            <div className="text-xs text-slate-400">
              Click any node in the graph to inspect its provider, configuration, latency, upstream/downstream links, and execution spans.
            </div>
          )}

          {/* Collaboration Inspector */}
          {executionDetail && (
            <div className="pt-3 border-t border-slate-800 space-y-2.5">
              <div className="flex items-center justify-between">
                <h4 className="text-xs font-bold uppercase tracking-wider text-sky-400">
                  Collaboration Replay
                </h4>
                <span className="text-[11px] px-2 py-0.5 rounded bg-slate-800 text-slate-200">
                  {executionDetail.status}
                </span>
              </div>
              <div className="text-xs text-slate-300 space-y-1">
                <div>
                  Execution: <span className="font-mono">{executionDetail.execution_id}</span>
                </div>
                {executionDetail.complaint_id && (
                  <div>
                    Complaint: <span className="font-mono">{executionDetail.complaint_id}</span>
                  </div>
                )}
                <div>
                  Human Review Required:{" "}
                  <span className="font-semibold">
                    {executionDetail.human_review_required === null
                      ? "Not evaluated"
                      : executionDetail.human_review_required
                      ? "Yes (Policy Enforced)"
                      : "No"}
                  </span>
                </div>
              </div>
              <div className="space-y-1.5 max-h-48 overflow-y-auto pr-1">
                {executionDetail.spans.map((sp, i) => (
                  <div
                    key={sp.event_id}
                    className="text-[11px] bg-slate-900 border border-slate-800 rounded px-2.5 py-1.5 flex items-center justify-between gap-2"
                  >
                    <span className="truncate">
                      {i + 1}. {sp.component_id}
                    </span>
                    <span className="text-slate-400 shrink-0">
                      {sp.latency_ms !== null ? `${sp.latency_ms}ms` : sp.status}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </AppShell>
  );
}
