import React from "react";

const paths = {
  chat: "M6 3h12a4 4 0 0 1 4 4v7a4 4 0 0 1-4 4h-3v4l-5-4H6a4 4 0 0 1-4-4V7a4 4 0 0 1 4-4z M7 10h.5m4 0h.5m4 0h.5",
  plus: "M12 2a10 10 0 1 0 .01 0 M7 12h10m-5-5v10",
  history: "M3 10a9 9 0 1 1 1 8 M2 5v6h6 M12 7v5l3 2",
  logout: "M10 3H4v18h6 M9 12h13m-5-5 5 5-5 5",
  spark: "m11 3 2.5 6.5L20 12l-6.5 2.5L11 21l-2.5-6.5L2 12l6.5-2.5z",
  latency: "m13 2-9 12h7l-1 8 10-13h-8z",
  calls: "m2 7 10-5 10 5-10 5z M2 12l10 5 10-5 M2 17l10 5 10-5",
  cost: "M3 6a9 4 0 1 0 18 0 9 4 0 1 0-18 0 M3 6v12c0 5 18 5 18 0V6 M3 12c0 5 18 5 18 0",
  model: "m12 2 9 5v10l-9 5-9-5V7z M3 7l9 5 9-5 M12 12v10",
  input: "M5 2h9l5 5v15H5z M14 2v6h5 M8 12h8 M8 16h6",
  output: "M11 4H4v16h16v-7 M14 3h7v7 M21 3l-10 10",
  route: "M4 5h7v14h8 M11 11h8 M16 8l3 3-3 3",
  metrics: "M4 20v-5 M9 20V9 M14 20V4 M19 20V11",
  send: "m2 10 20-8-6 20-5-8z M11 14 22 2",
};
export function Icon({ name }: { name: keyof typeof paths }) {
  return (
    <svg
      className="icon"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.65"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={paths[name]} />
    </svg>
  );
}
export function Monogram() {
  return (
    <svg viewBox="0 0 32 30" fill="none" aria-hidden="true">
      <path
        d="M3 26V6Q3 2 7 2h2l15 20V3h5v21q0 4-4 4h-2L8 8v18z"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinejoin="round"
      />
    </svg>
  );
}
