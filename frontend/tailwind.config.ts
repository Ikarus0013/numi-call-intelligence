import type { Config } from "tailwindcss";

const config: Config = {
  content: [
    "./app/**/*.{js,ts,jsx,tsx,mdx}",
    "./components/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  theme: {
    extend: {
      animation: {
        "fade-in": "fadeIn 150ms ease-out",
        // NUM-855: one-shot evidence pulse on the targeted transcript row.
        "pulse-wash": "pulseWash 600ms ease-out",
      },
      keyframes: {
        fadeIn: {
          "0%": { opacity: "0" },
          "100%": { opacity: "1" },
        },
        pulseWash: {
          "0%": { backgroundColor: "#F5EBDF" },
          "100%": { backgroundColor: "transparent" },
        },
      },
      colors: {
        // Numi brand palette (NUM-813) — mirrors the marketing site.
        // paper = app/sidebar background, surface = raised/active fills,
        // bronze = accent (icons, bars), bronze-deep = accent text on light,
        // ink = primary text on brand surfaces.
        paper: "#FAFAF8",
        surface: "#F3F0EB",
        bronze: {
          DEFAULT: "#B07540",
          deep: "#8A5A30",
        },
        ink: "#1B1814",
        // NUM-853 report tokens (NUM-855): warm neutrals + flat verdict
        // colors. Scoped to the call report / triage surfaces only; the
        // global warm-neutral sweep is separate design debt (spec §10).
        "ink-soft": "#5C544A",
        "ink-faint": "#8A8175",
        line: "#E5E0D8",
        "bronze-wash": "#F5EBDF",
        "verdict-yes": "#3F6B4F",
        "verdict-partial": "#9A6B2F",
        "verdict-no": "#9B3D2E",
        "verdict-na": "#8A8175",
        "zinc-950": "#09090b",
        "zinc-900": "#18181b",
        "zinc-800": "#27272a",
        "score-green": "#22c55e",
        "score-amber": "#f59e0b",
        "score-red": "#ef4444",
      },
    },
  },
  safelist: [
    "col-span-1",
    "col-span-2",
    "col-span-3",
    "col-span-4",
    "col-span-5",
    "col-span-6",
    "col-span-7",
    "col-span-8",
    "col-span-9",
    "col-span-10",
    "col-span-11",
    "col-span-12",
  ],
  plugins: [],
};

export default config;
