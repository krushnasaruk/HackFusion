import React from "react";
import { Check } from "lucide-react";
import { CITIZEN_STEPS, citizenProgress } from "@/lib/format";

/** Where a complaint stands, in the four words citizens see everywhere. */
export function Progress({ status }: { status: string }) {
  const { step, label } = citizenProgress(status);
  return (
    <ol aria-label="Progress" className="grid grid-cols-4 gap-2 text-[15px] leading-5 md:gap-3">
      {CITIZEN_STEPS.map((name, i) => {
        const done = i < step || step === CITIZEN_STEPS.length - 1;
        const current = i === step;
        return (
          <li
            key={name}
            aria-current={current ? "step" : undefined}
            className={`border-t-4 pt-2.5 ${i <= step ? "border-brand" : "border-brand-200"} ${
              current ? "font-semibold" : "text-iron"
            }`}
          >
            {done && <Check aria-hidden className="mr-0.5 inline size-3.5 text-brand md:mr-1 md:size-4" />}
            {current ? label : name}
            {done && !current && <span className="sr-only"> (done)</span>}
          </li>
        );
      })}
    </ol>
  );
}
