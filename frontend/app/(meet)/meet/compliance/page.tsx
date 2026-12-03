"use client";

// NUM-1107 (SProj3 §11-D): EU Compliancy page — embeds the CTO accuracy-gated
// data-flow animation (NUM-1103) plus the approved explainer copy.
//
// HARD ACCURACY GATE: the video and the copy below were signed off by the CTO
// under NUM-1040 (control-not-origin). Do NOT add any claim beyond what is here
// (no "100% sovereign", no model name, no EU-origin-model claim, no city, and
// never "no US processors").
//
// NUM-1333: the "Honest note" now ALSO covers live capture. Invite Numi and
// calendar auto-join shipped (NUM-1245/1286), so the old "live capture is on our
// roadmap, not covered" line was false and contradicted the welcome tour. The
// note is restated in control-not-origin terms: the live call runs on the
// customer's own Teams/Meet platform under that provider's terms, while Numi's
// capture, transcription, summary, and storage run on our EU infrastructure.
// The upload-path lead + body (incl. the scoped "no US processor sits in this
// path") are UNCHANGED. CTO re-confirmed 2026-08-05 (NUM-1333) with one
// tightening: the calendar clause must not end in an unscoped "meeting content
// never leaves the EU" (quotable out of context, and literally false for the
// live call, which the prior sentence concedes runs on the provider's
// platform). State it positively and Numi-scoped instead: Numi itself
// processes and stores meeting content exclusively in the EU.
//
// The animation is locale-switched by the app locale. Only `de`/`en` are live
// app locales today (settings language toggle); `nl` copy + asset are wired and
// NL-ready for when a Dutch locale is added. Unknown locales fall back to `en`.

import { useEffect, useState } from "react";
import { useLocale } from "next-intl";
import { Shield } from "iconoir-react";

type LocaleKey = "en" | "nl" | "de";

const ASSET_BASE = "/meet/compliance";

const CONTENT: Record<
  LocaleKey,
  {
    heading: string;
    file: string; // EN | NL | DE
    videoAria: string;
    lead: string;
    body: string;
    noteLabel: string;
    note: string;
  }
> = {
  en: {
    heading: "EU Compliancy",
    file: "EN",
    videoAria:
      "Animated data-flow: after upload, your meeting is transcribed, summarised and stored entirely on EU infrastructure.",
    lead: "Your meeting data path is EU-only after upload.",
    body: "You record your meeting in Teams or Zoom and upload the file to Numi. From that moment it is transcribed, diarized, summarized and stored entirely on infrastructure in Germany, using a summary model we run ourselves. No US processor sits in this path, even if someone on the original call was in the US.",
    noteLabel: "Honest note:",
    note: "this describes the upload path. Live meeting capture is now live too: Numi can join a Teams or Meet call directly (Invite Numi) or via calendar auto-join. In that case the call itself runs on your provider's own platform (Microsoft or Google) under their terms, while Numi's recording, transcription, summary, and storage all run on our EU infrastructure. Where Numi connects your calendar to know when to join, it reads only calendar metadata; Numi itself processes and stores your meeting content exclusively in the EU.",
  },
  nl: {
    heading: "EU-conformiteit",
    file: "NL",
    videoAria:
      "Geanimeerde dataflow: na het uploaden wordt uw vergadering volledig op EU-infrastructuur getranscribeerd, samengevat en opgeslagen.",
    lead: "Uw vergaderdata blijft na het uploaden volledig in de EU.",
    body: "U neemt uw vergadering op in Teams of Zoom en uploadt het bestand naar Numi. Vanaf dat moment wordt het volledig op infrastructuur in Duitsland getranscribeerd, van sprekerlabels voorzien, samengevat en opgeslagen, met een samenvattingsmodel dat we zelf draaien. Er zit geen Amerikaanse verwerker in dit pad, zelfs niet als iemand in het oorspronkelijke gesprek in de VS zat.",
    noteLabel: "Eerlijke kanttekening:",
    note: "dit beschrijft het upload-pad. Live opname is nu ook beschikbaar: Numi kan rechtstreeks deelnemen aan een Teams- of Meet-gesprek (Numi uitnodigen) of via automatisch agenda-deelnemen. Het gesprek zelf loopt dan op het eigen platform van uw aanbieder (Microsoft of Google) onder hun voorwaarden, terwijl de opname, transcriptie, samenvatting en opslag van Numi volledig op onze EU-infrastructuur draaien. Waar Numi uw agenda koppelt om te weten wanneer het moet deelnemen, worden alleen agenda-metadata gelezen; Numi zelf verwerkt en bewaart uw vergaderinhoud uitsluitend in de EU.",
  },
  de: {
    heading: "EU-Konformität",
    file: "DE",
    videoAria:
      "Animierter Datenfluss: nach dem Hochladen wird Ihr Meeting vollständig auf EU-Infrastruktur transkribiert, zusammengefasst und gespeichert.",
    lead: "Ihre Meeting-Daten bleiben nach dem Hochladen vollständig in der EU.",
    body: "Sie nehmen Ihr Meeting in Teams oder Zoom auf und laden die Datei zu Numi hoch. Ab diesem Moment wird sie vollständig auf Infrastruktur in Deutschland transkribiert, mit Sprecher-Labels versehen, zusammengefasst und gespeichert, mit einem Zusammenfassungsmodell, das wir selbst betreiben. Kein US-Dienstleister ist in diesem Pfad beteiligt, selbst wenn jemand im ursprünglichen Gespräch in den USA war.",
    noteLabel: "Ehrliche Anmerkung:",
    note: "Dies beschreibt den Upload-Pfad. Live-Meeting-Aufnahme ist jetzt ebenfalls verfügbar: Numi kann einem Teams- oder Meet-Anruf direkt beitreten (Numi einladen) oder per Kalender-Auto-Beitritt. Der Anruf selbst läuft dann auf der eigenen Plattform Ihres Anbieters (Microsoft oder Google) zu deren Bedingungen, während Numis Aufnahme, Transkription, Zusammenfassung und Speicherung vollständig auf unserer EU-Infrastruktur laufen. Wo Numi Ihren Kalender verbindet, um den Beitrittszeitpunkt zu kennen, werden nur Kalender-Metadaten gelesen; Numi selbst verarbeitet und speichert Ihre Meeting-Inhalte ausschließlich in der EU.",
  },
};

// prefers-reduced-motion: swap the autoplaying loop for the poster still. The
// poster is the fully-revealed final frame, so it stands alone.
function usePrefersReducedMotion() {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    setReduced(mq.matches);
    const onChange = (e: MediaQueryListEvent) => setReduced(e.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);
  return reduced;
}

export default function CompliancePage() {
  const locale = useLocale();
  const key: LocaleKey = (["en", "nl", "de"] as const).includes(
    locale as LocaleKey,
  )
    ? (locale as LocaleKey)
    : "en";
  const c = CONTENT[key];
  const reducedMotion = usePrefersReducedMotion();

  const video = `${ASSET_BASE}/EuDataFlow-16x9-${c.file}.mp4`;
  const poster = `${ASSET_BASE}/EuDataFlow-16x9-${c.file}-poster.png`;

  return (
    <div className="mx-auto max-w-3xl">
      <div className="mb-6 flex items-center gap-2">
        <Shield width={20} height={20} className="text-bronze-deep" />
        <h1 className="text-xl font-semibold text-gray-900">{c.heading}</h1>
      </div>

      <div className="overflow-hidden rounded-2xl border border-gray-200 bg-black">
        {reducedMotion ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img
            src={poster}
            alt={c.videoAria}
            className="block w-full"
            width={1920}
            height={1080}
          />
        ) : (
          <video
            key={video}
            className="block w-full"
            src={video}
            poster={poster}
            autoPlay
            muted
            loop
            playsInline
            aria-label={c.videoAria}
            width={1920}
            height={1080}
          />
        )}
      </div>

      <div className="mt-6 space-y-4">
        <p className="text-sm leading-relaxed text-gray-700">
          <span className="font-medium text-gray-900">{c.lead}</span> {c.body}
        </p>
        <div className="rounded-lg border border-dashed border-gray-300 bg-surface/40 p-4">
          <p className="text-xs leading-relaxed text-gray-500">
            <span className="font-medium text-gray-600">{c.noteLabel}</span>{" "}
            {c.note}
          </p>
        </div>
      </div>
    </div>
  );
}
