import React from "react";
import Link from "next/link";
import { CheckCircle2, ChevronDown, TriangleAlert } from "lucide-react";

export function Notice({
  tone,
  children,
  onRetry,
}: {
  tone: "error" | "success";
  children: React.ReactNode;
  onRetry?: () => void;
}) {
  const error = tone === "error";
  const Icon = error ? TriangleAlert : CheckCircle2;
  return (
    <div
      role={error ? "alert" : "status"}
      className={`flex flex-wrap items-center gap-x-4 gap-y-3 rounded-[4px] border bg-white px-5 py-4 text-[17px] leading-6 ${
        error ? "border-danger text-danger" : "border-ok text-ok"
      }`}
    >
      <Icon aria-hidden className="size-5 shrink-0" />
      <span className="min-w-0 flex-1">{children}</span>
      {onRetry && (
        <button type="button" onClick={onRetry} className="btn btn-ghost">
          Try again
        </button>
      )}
    </div>
  );
}

/** A label, optional hint and one control. The control must carry the same id. */
export function Field({
  id,
  label,
  hint,
  children,
  className = "",
}: {
  id: string;
  label: string;
  hint?: string;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={className}>
      <label htmlFor={id} className="mb-1.5 block font-semibold">
        {label}
        {hint && <span className="mt-0.5 block text-[16px] font-normal text-iron">{hint}</span>}
      </label>
      {children}
    </div>
  );
}

export interface KpiItem {
  label: string;
  value: string | number;
  /** What the figure counts, so nobody has to guess. */
  note: string;
  alarm?: boolean;
  link?: { href: string; label: string };
}

export function KpiRow({ items, label }: { items: KpiItem[]; label: string }) {
  return (
    <section
      aria-label={label}
      className="grid grid-cols-2 gap-x-8 gap-y-9 md:grid-cols-[repeat(auto-fit,minmax(180px,1fr))] lg:gap-x-10"
    >
      {items.map((item) => (
        <div key={item.label} className="flex flex-col items-start">
          <h2 className="text-[16px] font-semibold">{item.label}</h2>
          <p
            className={`mt-1 text-[44px] leading-[1.1] font-bold tracking-tight ${
              item.alarm ? "text-danger" : ""
            }`}
          >
            {item.value}
          </p>
          <p className="mt-1.5 max-w-[30ch] text-[15px] leading-[21px] text-iron">{item.note}</p>
          {item.link && (
            <Link href={item.link.href} className="text-link mt-1.5 py-1 text-[16px] font-medium">
              {item.link.label}
            </Link>
          )}
        </div>
      ))}
    </section>
  );
}

export function KpiSkeleton({ count }: { count: number }) {
  return (
    <div
      className="grid grid-cols-2 gap-x-8 gap-y-9 md:grid-cols-[repeat(auto-fit,minmax(180px,1fr))] lg:gap-x-10"
      role="status"
      aria-label="Loading figures"
    >
      {Array.from({ length: count }, (_, i) => (
        <div key={i} className="skeleton h-28" />
      ))}
    </div>
  );
}

export function ListSkeleton({ rows = 4, label = "Loading" }: { rows?: number; label?: string }) {
  return (
    <div role="status" aria-label={label} className="space-y-4">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="skeleton h-14" />
      ))}
    </div>
  );
}

export function SectionTitle({ children, action }: { children: React.ReactNode; action?: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-2">
      <h2 className="text-[26px] leading-8 font-bold tracking-tight">{children}</h2>
      {action}
    </div>
  );
}

export function Disclosure({
  title,
  children,
  open,
  group,
}: {
  title: string;
  children: React.ReactNode;
  open?: boolean;
  /** Disclosures sharing a group close each other. */
  group?: string;
}) {
  return (
    <details className="disclosure" open={open} name={group}>
      <summary>
        {title}
        <ChevronDown aria-hidden className="chevron size-5 text-brand" />
      </summary>
      <div className="pb-6">{children}</div>
    </details>
  );
}

export function Facts({ items }: { items: Array<[string, React.ReactNode]> }) {
  return (
    <dl className="flex flex-wrap gap-x-12 gap-y-5">
      {items.map(([term, value]) => (
        <div key={term}>
          <dt className="text-[15px] text-iron">{term}</dt>
          <dd className="mt-0.5 text-[18px] leading-6 font-semibold">{value}</dd>
        </div>
      ))}
    </dl>
  );
}
