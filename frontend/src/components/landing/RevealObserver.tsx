"use client";

import { useEffect } from "react";

const TARGETS = ".reveal-text, .reveal-words, .reveal-scale, .reveal-join";

export function RevealObserver() {
  useEffect(() => {
    const els = document.querySelectorAll(TARGETS);
    const observer = new IntersectionObserver(
      (entries) => {
        // Tells landing.css that reveals work, which cancels its show-everything fallback.
        document.documentElement.dataset.reveal = "on";
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          entry.target.classList.add("is-visible");
          observer.unobserve(entry.target);
        }
      },
      { threshold: 0.1 },
    );
    els.forEach((el) => observer.observe(el));

    return () => observer.disconnect();
  }, []);

  return null;
}
