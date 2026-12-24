"use client";

import { useEffect, useRef, useState } from "react";

const SAMPLES = [
  { lang: "en", label: "English", text: "There has been no water in our lane for three days." },
  { lang: "hi", label: "हिन्दी", text: "हमारी गली में तीन दिन से पानी नहीं आया है।" },
  { lang: "mr", label: "मराठी", text: "आमच्या गल्लीत तीन दिवसांपासून पाणी आलेले नाही." },
];

export function Languages() {
  const root = useRef<HTMLElement>(null);
  const timer = useRef<number | undefined>(undefined);
  const [index, setIndex] = useState(0);

  // Plays through the three languages once when scrolled into view, then rests.
  useEffect(() => {
    if (!root.current || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (!entry.isIntersecting) return;
        observer.disconnect();
        let step = 0;
        timer.current = window.setInterval(() => {
          step += 1;
          setIndex(step % SAMPLES.length);
          if (step === SAMPLES.length) window.clearInterval(timer.current);
        }, 2200);
      },
      { threshold: 0.5 },
    );
    observer.observe(root.current);
    return () => {
      observer.disconnect();
      window.clearInterval(timer.current);
    };
  }, []);

  const sample = SAMPLES[index];

  return (
    <section ref={root} className="bg-brand-tint">
      <div className="mx-auto max-w-[1600px] px-4 py-16 md:px-12 md:py-24">
        <h2 className="landing-h2 reveal-text">Write it the way you would say it</h2>
        <p
          lang={sample.lang}
          className="mt-10 min-h-[3.9em] max-w-[20em] text-[36px] font-bold leading-[1.3] tracking-[-0.02em] text-brand-ink md:min-h-[2.6em] md:text-[64px]"
        >
          {sample.text.split(" ").map((word, i) => (
            <span key={`${sample.lang}-${i}`}>
              <span className="sample-word" style={{ "--i": i } as React.CSSProperties}>
                {word}
              </span>{" "}
            </span>
          ))}
        </p>
        <div role="group" aria-label="Example language" className="mt-8 flex flex-wrap gap-2">
          {SAMPLES.map((item, i) => (
            <button
              key={item.lang}
              type="button"
              lang={item.lang}
              aria-pressed={i === index}
              onClick={() => {
                window.clearInterval(timer.current);
                setIndex(i);
              }}
              className={`h-12 px-6 ${i === index ? "btn-primary border border-brand" : "btn-ghost"}`}
            >
              {item.label}
            </button>
          ))}
        </div>
      </div>
    </section>
  );
}
