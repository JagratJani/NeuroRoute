export type Mode = "adaptive" | "fixed";
const mimeTypes = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  wav: "audio/wav",
  mp3: "audio/mpeg",
} as const;
type Attachment = {
  mime: (typeof mimeTypes)[keyof typeof mimeTypes];
  data: string;
};
type Question = {
  text: string;
  documents: boolean;
  mode: Mode;
  attachment?: Attachment;
};
export interface Step {
  step: string;
  ok: boolean;
  ms?: number | null;
  model?: string;
  input_tokens?: number | null;
  output_tokens?: number | null;
  cost_usd?: number | null;
  error?: string;
  http_status?: number;
}
export interface Run {
  id: string;
  answer: string;
  reason: string;
  confidence: string;
  status: string;
  route: string;
  routing_reason: string;
  latency_ms: number | null;
  model_calls: number;
  call_budget: number;
  cost_usd: number | null;
  trace: Step[];
  sources: { source: string; text: string; score: number }[];
}
async function attachment(file: File): Promise<Attachment> {
  const suffix = file.name.split(".").pop()?.toLowerCase() ?? "";
  if (!Object.hasOwn(mimeTypes, suffix))
    throw new Error("Choose a PNG, JPEG, WAV or MP3 file.");
  if (!file.size || file.size > 3_000_000)
    throw new Error("Choose a non-empty file of 3 MB or less.");
  const data = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1]);
    reader.onerror = () =>
      reject(new Error("Choose the file again and retry."));
    reader.readAsDataURL(file);
  });
  return { mime: mimeTypes[suffix as keyof typeof mimeTypes], data };
}
export async function ask(
  text: string,
  documents: boolean,
  mode: Mode,
  file?: File,
): Promise<Run> {
  const payload: Question = { text, documents, mode };
  if (file) payload.attachment = await attachment(file);
  const response = await fetch("/api/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(105000),
  });
  if (!response.ok)
    throw new Error(
      `Request failed (HTTP ${response.status}). Check the API connection and retry.`,
    );
  return response.json();
}
