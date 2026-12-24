"use client";

import { type ReactNode, useEffect, useRef, useState } from "react";
import { Pause, Play } from "lucide-react";

// Each title belongs to one shot. `from` is the cut time in public/landing/hero.mp4.
const SHOTS = [
  { from: 0, title: "Something not working?" },
  { from: 4.52, title: "Report it here." },
  { from: 9.04, title: "Someone takes it on." },
  { from: 13.56, title: "You confirm the fix." },
];

export function HeroFilm({ children }: { children: ReactNode }) {
  const video = useRef<HTMLVideoElement>(null);
  const [shot, setShot] = useState(0);
  const [playing, setPlaying] = useState(false);

  // Started here, not with autoPlay, so reduced-motion visitors keep the still poster.
  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    video.current?.play().catch(() => {});
  }, []);

  function toggle() {
    const film = video.current;
    if (!film) return;
    if (film.paused) film.play().catch(() => {});
    else film.pause();
  }

  return (
    <section className="hero relative isolate -mt-[72px] flex min-h-[100dvh] flex-col justify-end overflow-hidden bg-brand-ink text-white">
      <video
        ref={video}
        className="absolute inset-0 -z-20 size-full object-cover object-[42%_50%]"
        src="/landing/hero.mp4"
        poster="/landing/hero-poster.jpg"
        muted
        loop
        playsInline
        preload="metadata"
        aria-hidden
        tabIndex={-1}
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onTimeUpdate={(event) => {
          const now = event.currentTarget.currentTime;
          setShot(SHOTS.findLastIndex(({ from }) => now >= from));
        }}
      />
      <div aria-hidden className="hero-scrim absolute inset-0 -z-10" />

      <div className="mx-auto w-full max-w-[1600px] px-4 pt-24 pb-8 md:px-12 md:pb-12">
        <h1 className="text-[clamp(46px,8.2vw,132px)] font-bold leading-[0.98] tracking-[-0.035em]">
          <span className="sr-only">{SHOTS.map(({ title }) => title).join(" ")}</span>
          <span aria-hidden key={shot} className="block min-h-[1.96em] max-w-[10em] content-end">
            {SHOTS[shot].title.split(" ").map((word, i) => (
              <span key={word}>
                <span className="hero-word" style={{ "--i": i } as React.CSSProperties}>
                  {word}
                </span>{" "}
              </span>
            ))}
          </span>
        </h1>
        {children}
      </div>

      <button
        type="button"
        onClick={toggle}
        aria-label={playing ? "Pause background video" : "Play background video"}
        className="btn-film absolute top-[88px] right-4 flex size-12 items-center justify-center md:top-auto md:right-12 md:bottom-12"
      >
        {playing ? <Pause aria-hidden className="size-5" /> : <Play aria-hidden className="size-5" />}
      </button>
    </section>
  );
}
