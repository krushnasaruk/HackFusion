import type { CSSProperties } from "react";
import Image from "next/image";
import Link from "next/link";
import {
  ArrowRight,
  Ban,
  ChevronDown,
  Diamond,
  EyeOff,
  ScrollText,
  UserCheck,
} from "lucide-react";
import { HeroFilm } from "@/components/landing/HeroFilm";
import { Journey } from "@/components/landing/Journey";
import { Languages } from "@/components/landing/Languages";
import { RevealObserver } from "@/components/landing/RevealObserver";
import { SiteHeader } from "@/components/landing/SiteHeader";
import "./landing.css";

const CATEGORIES = [
  "Roads",
  "Water supply",
  "Streetlights and electricity",
  "Sanitation and waste",
  "Public health",
  "Land records",
  "Ration shops",
  "Schools",
  "Transport",
  "Agriculture",
  "Welfare schemes",
];

// Target days come from datasets/official/grievance_category_master.csv.
const REPORTS = [
  {
    src: "/landing/pothole-lane.jpg",
    alt: "Rural road with a long pothole full of rainwater",
    title: "Potholes and damaged roads",
    target: "Target: 5 days",
    span: "lg:col-span-7",
  },
  {
    src: "/landing/tangled-cables.jpg",
    alt: "Street pole carrying a dense tangle of electric cables",
    title: "Exposed wires",
    target: "Target: 1 day, always reviewed by a person",
    span: "lg:col-span-5",
  },
  {
    src: "/landing/water-tank.jpg",
    alt: "Overhead tank that supplies water to a village",
    title: "Leaking water pipelines",
    target: "Target: 3 days",
    span: "lg:col-span-4",
  },
  {
    src: "/landing/town-hospital.jpg",
    alt: "Courtyard of a municipal hospital in a Maharashtra town",
    title: "Health centre facilities",
    target: "Target: 5 days",
    span: "lg:col-span-5",
  },
  {
    src: "/landing/bus-stand.jpg",
    alt: "State transport buses parked at a bus station",
    title: "Bus stops and transport",
    target: "Target: 5 days",
    span: "lg:col-span-3",
  },
];

const SENSITIVE = [
  "Women's safety",
  "Child protection",
  "Exposed wires",
  "Public threats",
  "Confidential medical access",
];

const SAME_PROBLEM = [
  "No water since the pipe burst near the school.",
  "The pipeline is leaking beside the school gate.",
  "Water is flowing onto the road by the school.",
];

const TALUKAS = [
  "Ardhapur",
  "Bhokar",
  "Biloli",
  "Degloor",
  "Dharmabad",
  "Hadgaon",
  "Himayatnagar",
  "Kandhar",
  "Kinwat",
  "Loha",
  "Mahur",
  "Mudkhed",
  "Mukhed",
  "Naigaon",
  "Nanded",
  "Umri",
];

const OFFICER_TOOLS = [
  { title: "Similar past cases", body: "See how the district handled the same kind of problem before." },
  { title: "Linked reports", body: "Work on one incident instead of ten separate complaints." },
  { title: "Deadline risk", body: "An experimental model flags cases that may run late." },
];

const SAFEGUARDS = [
  {
    icon: Ban,
    title: "AI can never reject you",
    body: "The rules block automatic rejection for every complaint.",
    className: "bg-brand text-white md:col-span-3",
  },
  {
    icon: UserCheck,
    title: "Sensitive cases go to a person",
    body: "Human review is mandatory.",
    className: "bg-brand-pale text-brand-ink md:col-span-2",
  },
  {
    icon: EyeOff,
    title: "Your number stays masked",
    body: "Staff see a masked contact, not your full number.",
    className: "border border-brand-200 bg-brand-tint text-brand-ink md:col-span-2",
  },
  {
    icon: ScrollText,
    title: "Every step is on record",
    body: "Each decision is written to a log that cannot be edited or deleted.",
    className: "bg-brand-100 text-brand-ink md:col-span-3",
  },
];

const QUESTIONS = [
  {
    q: "Can I file a complaint today?",
    a: "This is a hackathon prototype running on synthetic data, not a live government service. You can try the full journey with a demo account. Reporting on WhatsApp is planned.",
  },
  {
    q: "Who can see my complaint?",
    a: "Officers see complaints for their own department. Your contact is masked in staff screens, and your identity is hidden in sensitive cases. An audit record is kept, so we do not promise full anonymity.",
  },
  {
    q: "How long will it take?",
    a: "Each category has a target number of days, from 1 day for an exposed wire to 15 days for a land record correction. Supervisors can see which cases may run late.",
  },
  {
    q: "What if the problem is not fixed?",
    a: "Dispute the proposed fix and say why. The case reopens and goes back to the department.",
  },
];

const CC = "https://creativecommons.org/licenses";
const COMMONS = "https://commons.wikimedia.org/wiki/File:";
const CREDITS = [
  { title: "Driving through potholes", by: "KEmel49", page: `${COMMONS}Driving_through_potholes.jpg`, license: "CC BY-SA 4.0", terms: `${CC}/by-sa/4.0/` },
  { title: "Road construction9", by: "Parvathisri", page: `${COMMONS}Road_construction9.jpg`, license: "CC BY-SA 3.0", terms: `${CC}/by-sa/3.0/` },
  { title: "New road in villages", by: "Tarunteja kenguva", page: `${COMMONS}New_road_in_villages.jpg`, license: "CC BY-SA 4.0", terms: `${CC}/by-sa/4.0/` },
  { title: "Tamil village street", by: "Karthickbala", page: `${COMMONS}Tamil_village_street.jpg`, license: "CC BY-SA 3.0", terms: `${CC}/by-sa/3.0/` },
  { title: "Patan Tahsil office, Satara district", by: "सुबोध कुलकर्णी", page: `${COMMONS}Patan_Tahsil_office,_Satara_district.jpg`, license: "CC BY-SA 4.0", terms: `${CC}/by-sa/4.0/` },
  { title: "Road Repairs Pump", by: "Drmarathe", page: `${COMMONS}Road_Repairs_Pump.JPG`, license: "CC BY-SA 3.0", terms: `${CC}/by-sa/3.0/` },
  { title: "Bore and water", by: "Bhaskaranaidu", page: `${COMMONS}Bore_and_water.JPG`, license: "Public domain", terms: `${COMMONS}Bore_and_water.JPG` },
  { title: "Overhead water tank Raichur Karnataka rural water supply India", by: "Vraj Acharya, WELL Labs", page: `${COMMONS}Overhead_water_tank_Raichur_Karnataka_rural_water_supply_India.jpg`, license: "CC BY-SA 4.0", terms: `${CC}/by-sa/4.0/` },
  { title: "India (Delhi) Chaos of cables", by: "Güldem Üstün from Istanbul, TURKEY", page: `${COMMONS}India_(Delhi)_Chaos_of_cables_(33871741001).jpg`, license: "CC BY 2.0", terms: `${CC}/by/2.0/` },
  { title: "Potholes on road", by: "KEmel49", page: `${COMMONS}Potholes_on_road.jpg`, license: "CC BY-SA 4.0", terms: `${CC}/by-sa/4.0/` },
  { title: "Arjuni Bus Station", by: "Sunandask", page: `${COMMONS}Arjuni_Bus_Station.jpg`, license: "CC BY-SA 4.0", terms: `${CC}/by-sa/4.0/` },
  { title: "Nagarpalika hospital Faizpur 1", by: "AbhiRiksh", page: `${COMMONS}Nagarpalika_hospital_Faizpur_1.jpg`, license: "CC BY-SA 3.0", terms: `${CC}/by-sa/3.0/` },
  { title: "An aerial view of submerged crop fields in Nanded district of Maharashtra on August 09, 2006", by: "Ministry of Home Affairs", page: `${COMMONS}An_aerial_view_of_submerged_crop_fields_in_Nanded_district_of_Maharashtra_on_August_09,_2006.jpg`, license: "GODL-India", terms: "https://data.gov.in/government-open-data-license-india" },
  { title: "Sunset at NH 7", by: "ArunaVenkatakumar", page: `${COMMONS}Sunset_at_NH_7.jpg`, license: "CC BY-SA 4.0", terms: `${CC}/by-sa/4.0/` },
  { title: "Electricity to villages", by: "Mathankumar", page: `${COMMONS}Electricity_to_villages_%5E_-_panoramio.jpg`, license: "CC BY-SA 3.0", terms: `${CC}/by-sa/3.0/` },
  { title: "Sunset Serenity on the Godavari", by: "Jay10092006", page: `${COMMONS}Sunset_Serenity_on_the_Godavari.jpg`, license: "CC BY-SA 4.0", terms: `${CC}/by-sa/4.0/` },
  { title: "Morning rise", by: "YOHIMDU", page: `${COMMONS}Morning_rise.jpg`, license: "CC BY-SA 4.0", terms: `${CC}/by-sa/4.0/` },
  { title: "Streets of Trivandrum, India", by: "Coverr", page: "https://coverr.co/videos/streets-of-trivandrum-india-0kswrnbk4r", license: "Coverr licence", terms: "https://coverr.co/license" },
  { title: "Hands typing on a cell phone", by: "Mixkit", page: "https://mixkit.co/free-stock-video/hands-of-a-person-typing-on-a-cell-phone-4915/", license: "Mixkit licence", terms: "https://mixkit.co/license/" },
];

const order = (i: number) => ({ "--i": i }) as CSSProperties;

function Words({ text, className }: { text: string; className?: string }) {
  return text.split(" ").flatMap((word, i) => [
    <span key={i} className={className} style={order(i)}>
      {word}
    </span>,
    " ",
  ]);
}

function ReportButton() {
  return (
    <Link
      href="/track/new"
      className="btn-primary flex h-[90px] w-full max-w-[395px] items-center justify-center gap-4 px-6 text-[22px] font-bold whitespace-nowrap"
    >
      <Diamond aria-hidden className="size-5 shrink-0" fill="currentColor" />
      Start your report now
    </Link>
  );
}

export default function HomePage() {
  return (
    <div className="landing relative min-h-[100dvh]">
      <RevealObserver />
      <SiteHeader />

      <main>
        <HeroFilm>
          <div className="hero-actions mt-6 flex flex-col gap-6">
            <p className="max-w-[36em] text-[18px] md:text-[20px] md:leading-[30px]">
              Tell us in Marathi, Hindi or English. TakrarSetu finds the right Nanded department and
              shows you every step.
            </p>
            <div className="flex flex-col gap-3 md:flex-row md:items-center md:gap-6">
              <ReportButton />
              <Link
                href="/track"
                className="btn-ghost btn-on-film flex h-12 w-full max-w-[395px] items-center justify-center gap-2 px-6 text-base md:w-auto"
              >
                Track a complaint
                <ArrowRight aria-hidden className="arrow size-4" />
              </Link>
            </div>
          </div>
        </HeroFilm>

        <section
          aria-label="What you can report"
          className="ticker overflow-hidden border-y border-black/[0.06] py-3"
        >
          <div className="ticker-track flex w-max font-mono text-[12.8px] leading-4 tracking-[1.28px] text-black/60 uppercase">
            {[0, 1, 2, 3, 4, 5].map((copy) => (
              <ul key={copy} aria-hidden={copy > 0} className="flex shrink-0">
                {CATEGORIES.map((category) => (
                  <li key={category}>{category}</li>
                ))}
              </ul>
            ))}
          </div>
        </section>

        <section id="what-to-report" className="mx-auto max-w-[1600px] px-4 py-16 md:px-12 md:py-24">
          <h2 className="landing-h2 reveal-text">What you can report</h2>
          <div className="mt-6 grid gap-x-6 gap-y-10 md:grid-cols-2 lg:grid-cols-12">
            {REPORTS.map(({ src, alt, title, target, span }, i) => (
              <figure key={src} style={order(i % 3)} className={`reveal-text ${span} ${i === 0 ? "md:col-span-2" : ""}`}>
                <div className="photo-drift relative h-[260px] overflow-hidden rounded-[4px] md:h-[340px] lg:h-[400px]">
                  <Image src={src} alt={alt} fill sizes="(min-width: 1024px) 50vw, 100vw" className="object-cover" />
                </div>
                <figcaption className="mt-4">
                  <span className="block text-[22px] font-bold leading-tight tracking-[-0.015em]">{title}</span>
                  <span className="mt-1 block text-iron">{target}</span>
                </figcaption>
              </figure>
            ))}
          </div>
        </section>

        <Journey />
        <Languages />

        <section className="sensitive relative isolate overflow-hidden bg-brand-ink text-white">
          <div className="photo-drift absolute inset-0 -z-20">
            <Image src="/landing/street-lamp.jpg" alt="" fill sizes="100vw" className="object-cover" />
          </div>
          <div aria-hidden className="absolute inset-0 -z-10 bg-brand-ink/75" />
          <div className="mx-auto flex min-h-[80dvh] max-w-[1600px] flex-col justify-end px-4 py-16 md:px-12 md:py-24">
            <h2 className="reveal-words max-w-[14em] text-[clamp(36px,5vw,76px)] font-bold leading-[1.05] tracking-[-0.025em]">
              <Words text="Some complaints need extra care" />
            </h2>
            <p className="reveal-text mt-6 max-w-[56ch] text-[20px] leading-[30px]">
              A person always reviews these, and staff screens hide who you are. AI cannot close them.
            </p>
            <ul className="mt-10 flex flex-wrap gap-x-10 gap-y-3 text-[20px] font-semibold text-brand-pale">
              {SENSITIVE.map((topic, i) => (
                <li key={topic} style={order(i)} className="reveal-text">
                  {topic}
                </li>
              ))}
            </ul>
            <p className="mt-10">
              In immediate danger, do not wait for a complaint. Call{" "}
              <a href="tel:112" className="font-bold underline underline-offset-4">
                112
              </a>
              .
            </p>
          </div>
        </section>

        <section className="mx-auto max-w-[1600px] px-4 py-16 md:px-12 md:py-24">
          <h2 className="landing-h2 reveal-text">One burst pipe, many reports</h2>
          <div className="mt-6 grid gap-6 lg:grid-cols-[7fr_5fr]">
            <ul className="grid gap-4">
              {SAME_PROBLEM.map((text, i) => (
                <li
                  key={text}
                  style={order(i)}
                  className="reveal-join flex items-center rounded-[4px] border border-brand-200 bg-brand-tint p-6 text-[20px] leading-[1.35] md:text-[26px]"
                >
                  {text}
                </li>
              ))}
            </ul>
            <div style={order(4)} className="reveal-scale flex flex-col justify-end gap-3 rounded-[4px] bg-brand p-7 text-white md:p-10">
              <p className="text-[clamp(30px,3vw,46px)] font-bold leading-[1.08] tracking-[-0.02em]">
                Linked as one incident
              </p>
              <p className="max-w-[40ch]">
                Every person keeps their own complaint ID and their own say on the fix.
              </p>
            </div>
          </div>
        </section>

        <section className="mx-auto max-w-[1600px] px-4 pb-16 md:px-12 md:pb-24">
          <h2 className="landing-h2 reveal-text">AI suggests. People decide.</h2>
          <div className="mt-6 grid gap-6 md:grid-cols-5">
            {SAFEGUARDS.map(({ icon: Icon, title, body, className }, i) => (
              <div
                key={title}
                style={order(i)}
                className={`reveal-scale flex min-h-[220px] flex-col justify-between gap-8 rounded-[4px] p-7 md:min-h-[260px] ${className}`}
              >
                <Icon aria-hidden strokeWidth={1.5} className="size-9" />
                <div>
                  <h3 className="text-[24px] font-bold leading-tight tracking-[-0.015em] md:text-[28px]">
                    {title}
                  </h3>
                  <p className="mt-2 max-w-[60ch]">{body}</p>
                </div>
              </div>
            ))}
          </div>
        </section>

        <section className="bg-brand-tint">
          <div className="mx-auto max-w-[1600px] px-4 py-16 md:px-12 md:py-24">
            <h2 className="landing-h2 reveal-text">All 16 talukas of Nanded district</h2>
            <ul className="reveal-words mt-6 flex flex-wrap gap-x-[0.7em] text-[clamp(30px,4.6vw,72px)] font-bold leading-[1.18] tracking-[-0.025em] text-brand">
              {TALUKAS.map((name, i) => (
                <li key={name} style={order(i)}>
                  {name}
                </li>
              ))}
            </ul>
            <figure className="mt-12">
              <div className="photo-drift reveal-scale relative aspect-[4/3] overflow-hidden rounded-[4px] md:aspect-[21/9]">
                <Image
                  src="/landing/nanded-fields.jpg"
                  alt="Aerial view of green fields surrounded by brown flood water"
                  fill
                  sizes="100vw"
                  className="object-cover"
                />
              </div>
              <figcaption className="mt-3 text-iron">
                Flooded fields in Nanded district, August 2006. Flood and storm damage has a 1 day
                target.
              </figcaption>
            </figure>
          </div>
        </section>

        <section id="officers" className="mx-auto max-w-[1600px] px-4 py-16 md:px-12 md:py-24">
          <div className="rounded-[4px] bg-brand-100 p-7 md:p-12">
            <h2 className="reveal-text text-[28px] font-bold leading-tight tracking-[-0.015em] md:text-[40px]">
              For officers and supervisors
            </h2>
            <dl className="mt-10 grid gap-8 md:grid-cols-[4fr_4fr_3fr] md:gap-12">
              {OFFICER_TOOLS.map(({ title, body }, i) => (
                <div key={title} style={order(i)} className="reveal-text border-t-2 border-brand pt-5">
                  <dt className="font-bold">{title}</dt>
                  <dd className="mt-2 max-w-[40ch] text-iron">{body}</dd>
                </div>
              ))}
            </dl>
            <Link href="/login" className="text-link mt-10 inline-block">
              Sign in
            </Link>
          </div>
        </section>

        <section id="questions" className="bg-brand-tint">
          <div className="mx-auto grid max-w-[1600px] gap-6 px-4 py-16 md:px-12 md:py-24 lg:grid-cols-[5fr_7fr] lg:gap-12">
            <h2 className="landing-h2 reveal-text">Common questions</h2>
            <div className="reveal-text">
              {QUESTIONS.map(({ q, a }, i) => (
                <details key={q} name="faq" open={i === 0} className="faq border-b border-brand-200">
                  <summary className="flex cursor-pointer items-center justify-between gap-6 py-6 font-semibold">
                    {q}
                    <ChevronDown aria-hidden className="chevron size-5 shrink-0 text-brand-deep" />
                  </summary>
                  <p className="max-w-[65ch] pb-6 text-iron">{a}</p>
                </details>
              ))}
            </div>
          </div>
        </section>

        <section className="mx-auto grid max-w-[1600px] gap-8 px-4 py-16 md:px-12 md:py-24 lg:grid-cols-[7fr_5fr] lg:gap-12">
          <div className="photo-drift reveal-scale relative aspect-[2/1] overflow-hidden rounded-[4px]">
            <Image
              src="/landing/godavari-sunset.jpg"
              alt="Sunset over the Godavari river"
              fill
              sizes="(min-width: 1024px) 58vw, 100vw"
              className="object-cover"
            />
          </div>
          <div className="flex flex-col justify-end">
            <h2 className="reveal-words mb-8 text-[clamp(36px,4vw,60px)] font-bold leading-[1.05] tracking-[-0.025em]">
              <Words text="Your street. Your say." />
            </h2>
            <ReportButton />
          </div>
        </section>
      </main>

      <footer className="border-t border-[rgb(222,226,230)] bg-brand pt-12 pb-6 text-white">
        <div className="mx-auto flex max-w-[1600px] flex-col gap-8 px-4 text-base md:px-12 lg:flex-row lg:items-end lg:justify-between">
          <div>
            <p className="text-2xl font-bold tracking-tight">TakrarSetu</p>
            <p className="mt-2 max-w-[52ch]">
              A hackathon prototype for Nanded district. It uses synthetic data and is not an
              official government service.
            </p>
          </div>
          <nav aria-label="Footer" className="flex flex-wrap gap-x-7 gap-y-3 underline underline-offset-4">
            <Link href="/track/new">Start your report now</Link>
            <Link href="/track">Track a complaint</Link>
            <Link href="/track/preferences">Alert settings</Link>
            <Link href="/login">Sign in</Link>
          </nav>
        </div>
        <details className="mx-auto mt-10 max-w-[1600px] px-4 text-sm md:px-12">
          <summary className="w-fit cursor-pointer underline underline-offset-4">
            Photo and film credits
          </summary>
          <p className="mt-4 max-w-[75ch]">
            Photos are cropped and colour-adjusted. Most were taken elsewhere in India and show the
            kind of problem, not a real complaint. The opening film is shared under CC BY-SA 4.0.
          </p>
          <ul className="mt-4 grid gap-x-12 gap-y-2 md:grid-cols-2">
            {CREDITS.map(({ title, by, page, license, terms }) => (
              <li key={title}>
                <a href={page} className="underline underline-offset-4">
                  {title}
                </a>
                , {by},{" "}
                <a href={terms} className="underline underline-offset-4">
                  {license}
                </a>
              </li>
            ))}
          </ul>
        </details>
      </footer>
    </div>
  );
}
