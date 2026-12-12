/**
 * Typed client for the Knowledge Brain API (Task 1). This is the ONLY way Task 2 gets product
 * facts: it never reads Task 1's database or code.
 *
 * - Every response is checked with a schema (a changed API fails loudly, not silently).
 * - Timeout per request; one retry for network errors, 503 and 504.
 * - Failures become KnowledgeUnavailableError, so callers can show "knowledge service unavailable"
 *   instead of drafting a reply without facts.
 */
import { z } from "zod";

export const SourceSchema = z.object({
  label: z.string(),
  article_id: z.string(),
  title: z.string(),
  url: z.string(),
  section: z.string(),
  relevance: z.number(),
  expert_answer: z.boolean(),
});

export const KnowledgeAnswerSchema = z.object({
  request_id: z.string(),
  status: z.enum(["answered", "partial", "insufficient_evidence"]),
  answer: z.string(),
  missing: z.string().nullable().optional(),
  sources: z.array(SourceSchema),
  images: z.array(z.object({ src: z.string(), description: z.string().nullable() }).passthrough()),
  needs_human: z.boolean(),
  escalation_id: z.number().nullable().optional(),
  top_relevance: z.number().nullable(),
  model: z.string().nullable(),
  prompt_version: z.string(),
  input_tokens: z.number(),
  output_tokens: z.number(),
  latency_ms: z.number(),
});
export type KnowledgeAnswer = z.infer<typeof KnowledgeAnswerSchema>;
export type KnowledgeSource = z.infer<typeof SourceSchema>;

const ErrorSchema = z.object({ error: z.object({ code: z.string(), message: z.string() }) });

export class KnowledgeUnavailableError extends Error {
  override readonly name = "KnowledgeUnavailableError";
}
export class KnowledgeRequestError extends Error {
  override readonly name = "KnowledgeRequestError";
}

export interface KnowledgeClientOptions {
  baseUrl: string;
  apiKey?: string;
  timeoutMs?: number;
  /** Injected in tests. */
  fetchFn?: typeof fetch;
  retryDelayMs?: number;
}

export interface AskOptions {
  /** Background for the question (e.g. the email). Never treated as a fact source by Task 1. */
  context?: string;
  /** Open an expert task in Task 1 if the answer is not found. */
  createEscalation?: boolean;
  requestId?: string;
}

export class KnowledgeClient {
  private readonly baseUrl: string;
  private readonly apiKey: string | undefined;
  private readonly timeoutMs: number;
  private readonly fetchFn: typeof fetch;
  private readonly retryDelayMs: number;

  constructor(options: KnowledgeClientOptions) {
    this.baseUrl = options.baseUrl.replace(/\/$/, "");
    this.apiKey = options.apiKey;
    this.timeoutMs = options.timeoutMs ?? 60_000;
    this.fetchFn = options.fetchFn ?? fetch;
    this.retryDelayMs = options.retryDelayMs ?? 2_000;
  }

  async ask(question: string, options: AskOptions = {}): Promise<KnowledgeAnswer> {
    const body = {
      question: question.slice(0, 2000),
      context: options.context?.slice(0, 4000) ?? null,
      create_escalation: options.createEscalation ?? true,
    };
    const json = await this.request("POST", "/query", body, options.requestId);
    const parsed = KnowledgeAnswerSchema.safeParse(json);
    if (!parsed.success) {
      throw new KnowledgeUnavailableError(`Knowledge Brain returned an unexpected shape: ${parsed.error.message.slice(0, 200)}`);
    }
    return parsed.data;
  }

  /** Put a question in Task 1's expert queue; the expert's answer later becomes knowledge. */
  async createEscalation(question: string, reason: string): Promise<{ id: number; status: string }> {
    const json = await this.request("POST", "/escalations", { question: question.slice(0, 2000), reason: reason.slice(0, 500) });
    return z.object({ id: z.number(), status: z.string() }).passthrough().parse(json);
  }

  async health(): Promise<{ status: string; model_ready: boolean; articles: number }> {
    const json = await this.request("GET", "/health");
    return z.object({ status: z.string(), model_ready: z.boolean(), articles: z.number() }).parse(json);
  }

  private async request(method: "GET" | "POST", path: string, body?: unknown, requestId?: string): Promise<unknown> {
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (this.apiKey) headers["X-API-Key"] = this.apiKey;
    if (requestId) headers["X-Request-ID"] = requestId;

    let lastError = "";
    for (let attempt = 1; attempt <= 2; attempt++) {
      let response: Response;
      try {
        response = await this.fetchFn(`${this.baseUrl}${path}`, {
          method,
          headers,
          ...(body === undefined ? {} : { body: JSON.stringify(body) }),
          signal: AbortSignal.timeout(this.timeoutMs),
        });
      } catch (err) {
        lastError = err instanceof Error ? `${err.name}: ${err.message}` : String(err);
        if (attempt === 1) await sleep(this.retryDelayMs);
        continue;
      }

      if (response.ok) return response.json();
      const message = await errorMessage(response);
      if (response.status === 503 || response.status === 504) {
        lastError = `HTTP ${response.status}: ${message}`;
        if (attempt === 1) await sleep(this.retryDelayMs);
        continue;
      }
      // 4xx: our request is wrong (bad input, missing key). Retrying will not help.
      throw new KnowledgeRequestError(`HTTP ${response.status}: ${message}`);
    }
    throw new KnowledgeUnavailableError(`Knowledge Brain unavailable: ${lastError}`);
  }
}

async function errorMessage(response: Response): Promise<string> {
  try {
    const parsed = ErrorSchema.safeParse(await response.json());
    return parsed.success ? `${parsed.data.error.code}: ${parsed.data.error.message}` : response.statusText;
  } catch {
    return response.statusText;
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}
