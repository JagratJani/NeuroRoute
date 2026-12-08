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
  conversation_id?: string;
  filename?: string;
  attachment_id?: string;
  text: string;
  documents: boolean;
  mode: Mode;
  attachment?: Attachment;
};
export interface Step {
  step: string;
  plan_status?: "accepted" | "rejected";
  provider_status?: "completed";
  reason?: string;
  ok: boolean;
  ms?: number | null;
  model?: string;
  input_tokens?: number | null;
  output_tokens?: number | null;
  cost_usd?: number | null;
  error?: string;
  http_status?: number;
}
type FileReference = {id: string; name: string; mime: string; result_id?: string; supporting_results?: {id:string; name:string; result_id:string}[]};
export interface Run {
  uploaded_file?: FileReference;
  attachment_used?: FileReference;
  conversation_id: string;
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
  planned_steps?: { id: string; op: string; input: string; depends_on: string[] }[];
  executed_steps?: { id: string; op: string; outcome: string; ms: number; reason?: string }[];
  decisions?: string[];
  stop_reason?: string;
  tool_calls?: number;
  budget?: { charged_tokens: number; token_limit: number; elapsed_ms: number; time_limit_ms: number };
  search_suggestions?: string;
  sources: { source: string; text: string; score?: number; url?: string }[];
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
export interface User {
  id: string;
  email: string;
}
export interface ChatSummary {
  id: string;
  title: string;
  updated: string;
}
export type Message =
  { role: "user"; text: string } | { role: "assistant"; run: Run };
export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function request<T>(
  path: string,
  options: {
    body?: unknown;
    user?: User;
    signal?: AbortSignal;
  } = {},
): Promise<T> {
  const response = await fetch("/api" + path, {
    method: options.body === undefined ? "GET" : "POST",
    credentials: "same-origin",
    cache: "no-store",
    headers: {
      ...(options.body === undefined
        ? {}
        : { "Content-Type": "application/json", "X-NeuroRoute-CSRF": "1" }),
      ...(options.user ? { "X-NeuroRoute-User": options.user.id } : {}),
    },
    body: JSON.stringify(options.body),
    signal: options.signal,
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new ApiError(
      response.status,
      typeof error.detail === "string"
        ? error.detail
        : response.status === 422
          ? "Check the submitted fields and try again."
          : `Request failed (HTTP ${response.status}). Check the API connection and retry.`,
    );
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

export async function ask(
  text: string,
  documents: boolean,
  mode: Mode,
  file: File | undefined,
  conversation_id: string | undefined,
  user: User,
  signal: AbortSignal,
  attachment_id?: string,
): Promise<Run> {
  const payload: Question = { text, documents, mode, conversation_id };
  if (file) {
    payload.filename = file.name;
    payload.attachment = await attachment(file);
  } else if (attachment_id) payload.attachment_id = attachment_id;
  return request<Run>("/ask", {
    body: payload,
    user,
    signal: AbortSignal.any([signal, AbortSignal.timeout(105000)]),
  });
}
