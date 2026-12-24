import React from "react";
import {
  CheckCircle2,
  CircleDashed,
  CircleHelp,
  Clock3,
  type LucideIcon,
  RotateCcw,
  TriangleAlert,
  Wrench,
} from "lucide-react";
import { STAFF_STATUS, humanize } from "@/lib/format";

const STATUS_ICON: Record<string, LucideIcon> = {
  awaiting_review: CircleDashed,
  under_review: Clock3,
  clarification_requested: CircleHelp,
  resolution_proposed: Wrench,
  resolved: CheckCircle2,
  closed: CheckCircle2,
  reopened: RotateCcw,
};

export function StatusBadge({ value }: { value: string }) {
  const Icon = STATUS_ICON[value] ?? CircleDashed;
  return (
    <span className="inline-flex items-center gap-1.5 font-medium whitespace-nowrap">
      <Icon aria-hidden className="size-[18px] shrink-0 text-brand" />
      {STAFF_STATUS[value] ?? humanize(value)}
    </span>
  );
}

export function RiskBadge({ value }: { value: string | null | undefined }) {
  if (!value || value === "insufficient_evidence" || value === "unknown") {
    return <span className="text-iron">Not enough data</span>;
  }
  const serious = value === "high" || value === "critical";
  return (
    <span
      className={`inline-flex items-center gap-1.5 whitespace-nowrap ${serious ? "font-semibold text-danger" : ""}`}
    >
      {serious && <TriangleAlert aria-hidden className="size-[18px] shrink-0" />}
      {humanize(value)}
    </span>
  );
}
