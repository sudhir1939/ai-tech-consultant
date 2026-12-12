/** Test doubles: a scripted model and a fake Knowledge Brain HTTP server (via fetch). */
import { KnowledgeClient } from "../src/knowledge-client/client.ts";
import type { LLM, LLMResult } from "../src/llm.ts";
import type { Email } from "../src/email/types.ts";

export class FakeLLM implements LLM {
  readonly model = "fake-model";
  readonly prompts: string[] = [];
  constructor(private readonly replies: string[]) {}

  async generate(_system: string, prompt: string): Promise<LLMResult> {
    this.prompts.push(prompt);
    const text = this.replies.shift();
    if (text === undefined) throw new Error("FakeLLM: no more scripted replies");
    return { text, model: this.model, inputTokens: 100, outputTokens: 50, latencyMs: 1 };
  }
}

export const classification = (category: string, risk = "low", productQuestion: string | null = "How do I do it?"): string =>
  JSON.stringify({ category, risk, summary: "Customer wants help.", product_question: productQuestion, urgent: false });

export const draftReply = (reply: string): string =>
  JSON.stringify({ reply, sources_used: ["S1"], follow_up: { needed: false, in_days: null, note: null }, commitments: [] });

export const kbAnswer = (status: "answered" | "partial" | "insufficient_evidence" = "answered", url = "https://support.brilliantdirectories.com/support/solutions/articles/1-x") => ({
  request_id: "r1",
  status,
  answer: status === "answered" ? "Go to Settings [S1]." : "The help center does not cover this question.",
  missing: null,
  sources: status === "answered" ? [{ label: "S1", article_id: "1", title: "Doc", url, section: "s", relevance: 0.8, expert_answer: false }] : [],
  images: [],
  needs_human: status !== "answered",
  escalation_id: null,
  top_relevance: 0.8,
  model: "m",
  prompt_version: "answer_v1",
  input_tokens: 1,
  output_tokens: 1,
  latency_ms: 5,
});

/** A KnowledgeClient whose HTTP calls go to a function instead of the network. */
export function fakeKnowledge(handler: (body: unknown) => Response | Promise<Response>): { client: KnowledgeClient; calls: unknown[] } {
  const calls: unknown[] = [];
  const fetchFn = (async (_url: string | URL | Request, init?: RequestInit) => {
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push(body);
    return handler(body);
  }) as typeof fetch;
  return { client: new KnowledgeClient({ baseUrl: "http://kb.test", fetchFn, retryDelayMs: 0 }), calls };
}

export const json = (data: unknown, status = 200): Response =>
  new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });

export const email = (body: string, extra: Partial<Email> = {}): Email => ({
  id: "T1",
  from: { name: "Pat Lee", address: "pat@example.com" },
  subject: "Question",
  body,
  receivedAt: "2026-12-01T00:00:00Z",
  thread: [],
  ...extra,
});

/** A model that answers by looking at which prompt it got (classify / draft / learn). */
export class RoutingLLM implements LLM {
  readonly model = "routing-fake";
  calls = 0;
  constructor(
    public category: string = "how_to",
    public replyText: string = "Hi Pat,\n\nThank you so much for reaching out to us today, we are always happy to help. Go to Settings.\n\nWarm regards,\nThe Support Team",
    public rules: string[] = ["Keep replies under 80 words."],
  ) {}

  async generate(system: string, prompt: string): Promise<LLMResult> {
    this.calls += 1;
    let text: string;
    if (system.includes("You sort customer emails")) text = classification(this.category, "low");
    else if (system.includes("You improve the writing rules")) text = JSON.stringify({ rules: this.rules, changes: "test" });
    // With learned rules in the prompt, the fake writes the shorter text reviewers prefer.
    else text = draftReply(system.includes("STYLE RULES LEARNED") ? "Hi Pat, go to Settings. The Support Team" : this.replyText);
    void prompt;
    return { text, model: this.model, inputTokens: 10, outputTokens: 5, latencyMs: 1 };
  }
}
