export interface TranscriptEntry {
  speaker: "Rep" | "Prospect";
  time?: string;
  text: string;
}

export type CallType = "cold_call" | "discovery" | "demo" | "follow_up" | "closing" | "other";

export interface Call {
  id: string;
  repId: string;
  repName: string;
  date: string;
  prospectType: string;
  callType?: CallType;
  duration: string;
  score: number;
  status: "done" | "processing" | "error";
  issues: string[];
  summary?: string;
  strengths?: string[];
  improvements?: string[];
  transcript?: TranscriptEntry[];
}

export interface Rep {
  id: string;
  name: string;
  callCount: number;
  avgScore: number;
  topWeakness: string;
}

export const ISSUE_LABELS: Record<string, string> = {
  too_fast: "Too Fast",
  no_discovery: "No Discovery",
  no_value_prop: "No Value Prop",
  objection_missed: "Objection Missed",
  too_long: "Too Long",
  good_call: "Good Call",
};

export const CALLS: Call[] = [
  {
    id: "c1",
    repId: "r1",
    repName: "Anna Müller",
    date: "2026-05-10",
    prospectType: "SaaS / Mid-Market",
    callType: "cold_call",
    duration: "18:42",
    score: 82,
    status: "done",
    issues: ["objection_missed"],
    summary: "Guter Call mit starker Discovery-Phase. Abschluss hätte decisiver sein können.",
    strengths: ["Aktives Zuhören", "Klare Bedarfsermittlung", "Gute Rapport-Aufbauphase"],
    improvements: ["Konkretere Abschlussfrage stellen", "Nächste Schritte schriftlich fixieren"],
    transcript: [
      { speaker: "Rep", time: "00:00", text: "Hallo! Schön, dass wir heute sprechen. Wie läuft es bei Ihnen aktuell mit der Lead-Qualifizierung?" },
      { speaker: "Prospect", time: "00:12", text: "Ehrlich gesagt kämpfen wir da noch. Unser Team verliert viel Zeit mit Leads, die nie kaufen." },
      { speaker: "Rep", time: "00:28", text: "Das kenne ich gut. Was wäre für Sie der Idealfall – was müsste sich konkret ändern?" },
    ],
  },
  {
    id: "c2",
    repId: "r2",
    repName: "Ben Kraft",
    date: "2026-05-09",
    prospectType: "Agency / SMB",
    callType: "follow_up",
    duration: "11:05",
    score: 47,
    status: "done",
    issues: ["no_discovery", "no_value_prop"],
    summary: "Feature-Pitch ohne vorherige Bedarfsermittlung. Prospect verlor schnell das Interesse.",
    strengths: ["Gute Produktkenntnisse"],
    improvements: [
      "Erst Probleme verstehen, dann Lösung pitchen",
      "Klaren nächsten Schritt vereinbaren",
      "Weniger reden, mehr fragen",
    ],
    transcript: [
      { speaker: "Rep", time: "00:00", text: "Hallo! Ich möchte Ihnen kurz unser Tool vorstellen. Wir haben eine KI-Plattform mit 12 Modulen, automatischer Transkription, Echtzeit-Scoring, CRM-Integration und..." },
      { speaker: "Prospect", time: "00:18", text: "Moment – ich weiß noch nicht mal, was das Problem lösen soll." },
      { speaker: "Rep", time: "00:22", text: "Natürlich, also das Tool kann Calls aufzeichnen, analysieren, Scores vergeben und..." },
    ],
  },
  {
    id: "c3",
    repId: "r1",
    repName: "Anna Müller",
    date: "2026-05-08",
    prospectType: "E-Commerce / Growth",
    callType: "cold_call",
    duration: "22:17",
    score: 71,
    status: "done",
    issues: ["objection_missed"],
  },
  {
    id: "c4",
    repId: "r3",
    repName: "Clara Berg",
    date: "2026-05-08",
    prospectType: "Consulting / Enterprise",
    callType: "discovery",
    duration: "31:00",
    score: 91,
    status: "done",
    issues: [],
    summary: "Exzellenter Gesprächsverlauf. Klare Bedarfsermittlung, starke Positionierung, Demo-Termin vereinbart.",
    strengths: [
      "Tiefgehende Discovery-Fragen",
      "Einwände proaktiv adressiert",
      "Konkreten nächsten Schritt gesichert",
    ],
    improvements: [
      "Gelegentlich Stille nach Fragen aushalten",
    ],
    transcript: [
      { speaker: "Rep", time: "00:00", text: "Guten Tag! Ich bin Clara Berg von Acme. Ich hoffe, der Anruf passt gerade?" },
      { speaker: "Prospect", time: "00:06", text: "Ja, kurz. Was ist das Thema?" },
      { speaker: "Rep", time: "00:09", text: "Danke. Ich arbeite mit Consulting-Firmen zusammen, die ihr Business Development skalieren wollen. Darf ich fragen: Wie viele neue Kunden qualifizieren Sie pro Monat?" },
      { speaker: "Prospect", time: "00:20", text: "Derzeit etwa 15 bis 20. Aber die Qualität schwankt stark." },
      { speaker: "Rep", time: "00:27", text: "Was meinen Sie mit Qualitätsschwankungen – ist das eher ein Problem der Lead-Quelle oder der Qualifizierung im Gespräch?" },
      { speaker: "Prospect", time: "00:38", text: "Beides. Aber vor allem – manche Berater qualifizieren gut, andere schlechter. Wir sehen nicht warum." },
      { speaker: "Rep", time: "00:47", text: "Genau das machen wir sichtbar. Würde es helfen, das live zu sehen? 20 Minuten nächste Woche?" },
      { speaker: "Prospect", time: "00:56", text: "Ja. Donnerstag 14 Uhr wäre möglich." },
    ],
  },
  {
    id: "c5",
    repId: "r2",
    repName: "Ben Kraft",
    date: "2026-05-07",
    prospectType: "SaaS / Startup",
    callType: "cold_call",
    duration: "08:55",
    score: 39,
    status: "done",
    issues: ["too_fast", "too_long"],
  },
];

export const REPS: Rep[] = [
  { id: "r1", name: "Anna Müller", callCount: 2, avgScore: 77, topWeakness: "objection_missed" },
  { id: "r2", name: "Ben Kraft", callCount: 2, avgScore: 43, topWeakness: "no_discovery" },
  { id: "r3", name: "Clara Berg", callCount: 1, avgScore: 91, topWeakness: "objection_missed" },
];

export type Role = "manager" | "rep";

export interface DemoUser {
  email: string;
  password: string;
  name: string;
  role: Role;
  repId: string;
}

export const DEMO_CREDENTIALS: DemoUser[] = [
  {
    email: "manager@acme.de",
    password: "demopass-local",
    name: "Manager Demo",
    role: "manager",
    repId: "m1",
  },
  {
    email: "anna@acme.de",
    password: "demopass-local",
    name: "Anna Müller",
    role: "rep",
    repId: "r1",
  },
  {
    email: "ben@acme.de",
    password: "demopass-local",
    name: "Ben Kraft",
    role: "rep",
    repId: "r2",
  },
];
