"use client";

import { useEffect, useRef, useState } from "react";
import Image from "next/image";

const STEPS = [
  {
    title: "You describe it",
    body: "Write a few lines in the portal: what is wrong and where. Reporting on WhatsApp is planned.",
    status: "Draft",
    photo: { src: "/landing/broken-drain.jpg", alt: "Village lane with a broken drain running down the middle" },
  },
  {
    title: "AI drafts, you approve",
    body: "It suggests the category and place, and asks if something is missing. Nothing is sent until you approve it.",
    status: "Ready to send",
    photo: { src: "/landing/phone-hands.jpg", alt: "Two hands typing a message on a phone" },
  },
  {
    title: "Fixed rules choose the department",
    body: "The district category sheet sets the department and the target days. Unclear or sensitive cases go to a person.",
    status: "Awaiting review",
    photo: { src: "/landing/tahsil-office.jpg", alt: "Tahsil office building with a flagpole at the entrance" },
  },
  {
    title: "An officer works on it",
    body: "They investigate, ask you questions if they need to, and propose a fix with evidence.",
    status: "Resolution proposed",
    photo: { src: "/landing/repair-pump.jpg", alt: "Pump clearing water from a road repair site" },
  },
  {
    title: "You have the last word",
    body: "Confirm the fix, or dispute it and the case reopens. Sensitive cases also need a supervisor's sign-off.",
    status: "Resolved",
    photo: { src: "/landing/hand-pump.jpg", alt: "Hands filling a pot with clean water at a village hand pump" },
  },
];

export function Journey() {
  const list = useRef<HTMLOListElement>(null);
  const [active, setActive] = useState(0);

  useEffect(() => {
    if (!list.current) return;
    const items = Array.from(list.current.querySelectorAll("li"));
    // Only a thin band around mid-screen counts, so one step is active at a time.
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) setActive(items.indexOf(entry.target as HTMLLIElement));
        }
      },
      { rootMargin: "-50% 0px -49% 0px" },
    );
    items.forEach((item) => observer.observe(item));
    return () => observer.disconnect();
  }, []);

  return (
    <section id="how-it-works" className="mx-auto max-w-[1600px] px-4 py-16 md:px-12 md:py-24">
      <div className="grid gap-12 lg:grid-cols-[5fr_7fr]">
        <div className="self-start lg:sticky lg:top-28">
          <h2 className="landing-h2 reveal-text">How a complaint moves</h2>
          {/* Decorative echo of the list, which already carries the full story for screen readers. */}
          <div
            aria-hidden
            className="mt-6 hidden overflow-hidden rounded-[4px] bg-brand-ink lg:block"
          >
            <div className="relative aspect-[3/2] bg-brand">
              {STEPS.map(({ title, photo }, i) => (
                <Image
                  key={title}
                  src={photo.src}
                  alt=""
                  fill
                  sizes="40vw"
                  className={`journey-photo object-cover ${i === active ? "" : "opacity-0"}`}
                />
              ))}
            </div>
            <div className="p-7">
            <p className="text-brand-pale">Where it stands</p>
            <p className="mt-2 text-[clamp(32px,3.2vw,48px)] font-bold leading-[1.05] tracking-[-0.02em] text-white">
              <span key={active} className="status-swap">
                {STEPS[active].status}
              </span>
            </p>
            </div>
          </div>
        </div>

        <div className="relative pl-8 md:pl-12">
          <div aria-hidden className="absolute inset-y-0 left-0 w-0.5 bg-brand-200" />
          <ol ref={list} className="journey-list">
            <div aria-hidden className="journey-progress absolute inset-y-0 left-0 w-0.5 bg-brand" />
            {STEPS.map((step, i) => (
              <li key={step.title} className="py-6 lg:flex lg:min-h-[44vh] lg:flex-col lg:justify-center">
                <h3
                  className={`text-[26px] font-bold leading-tight tracking-[-0.015em] transition-colors duration-150 md:text-[32px] ${
                    i === active ? "text-brand" : "text-iron"
                  }`}
                >
                  {step.title}
                </h3>
                <p className="mt-2 max-w-[60ch] text-iron">{step.body}</p>
                <div className="relative mt-6 aspect-[3/2] overflow-hidden rounded-[4px] lg:hidden">
                  <Image src={step.photo.src} alt={step.photo.alt} fill sizes="100vw" className="object-cover" />
                </div>
              </li>
            ))}
          </ol>
        </div>
      </div>
    </section>
  );
}
