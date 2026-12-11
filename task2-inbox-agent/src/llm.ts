/**
 * One door to every language model. The agent calls `llm.generate()` and never knows which
 * company answered. Every call returns token counts and time taken, for cost/speed evals.
 */
import type { Settings } from "./config.ts";

export interface LLMResult {
  readonly text: string;
  readonly model: string;
  readonly inputTokens: number;
  readonly outputTokens: number;
  readonly latencyMs: number;
}

export interface LLM {
  readonly model: string;
  generate(system: string, prompt: string): Promise<LLMResult>;
}

export class GeminiLLM implements LLM {
  private clientPromise: Promise<import("@google/genai").GoogleGenAI>;

  constructor(readonly model: string, apiKey: string) {
    this.clientPromise = import("@google/genai").then(({ GoogleGenAI }) => new GoogleGenAI({ apiKey }));
  }

  async generate(system: string, prompt: string): Promise<LLMResult> {
    const client = await this.clientPromise;
    const start = performance.now();
    const response = await client.models.generateContent({
      model: this.model,
      contents: prompt,
      config: { systemInstruction: system, temperature: 0 },
    });
    return {
      text: response.text ?? "",
      model: this.model,
      inputTokens: response.usageMetadata?.promptTokenCount ?? 0,
      outputTokens: response.usageMetadata?.candidatesTokenCount ?? 0,
      latencyMs: Math.round(performance.now() - start),
    };
  }
}

export class ClaudeLLM implements LLM {
  private clientPromise: Promise<import("@anthropic-ai/sdk").default>;

  constructor(readonly model: string, apiKey: string) {
    this.clientPromise = import("@anthropic-ai/sdk").then(({ default: Anthropic }) => new Anthropic({ apiKey }));
  }

  async generate(system: string, prompt: string): Promise<LLMResult> {
    const client = await this.clientPromise;
    const start = performance.now();
    const response = await client.messages.create({
      model: this.model,
      max_tokens: 1500,
      system,
      messages: [{ role: "user", content: prompt }],
    });
    const text = response.content.map((block) => (block.type === "text" ? block.text : "")).join("");
    return {
      text,
      model: this.model,
      inputTokens: response.usage.input_tokens,
      outputTokens: response.usage.output_tokens,
      latencyMs: Math.round(performance.now() - start),
    };
  }
}

export function createLLM(settings: Settings, provider = settings.llmProvider, model?: string): LLM {
  if (provider === "anthropic") {
    const key = process.env["ANTHROPIC_API_KEY"];
    if (!key) throw new Error("ANTHROPIC_API_KEY is missing from .env");
    return new ClaudeLLM(model ?? settings.anthropicModel, key);
  }
  const key = process.env["GEMINI_API_KEY"];
  if (!key) throw new Error("GEMINI_API_KEY is missing from .env");
  return new GeminiLLM(model ?? settings.geminiModel, key);
}

/** Pull the first JSON object out of a model reply (handles ```json fences and chatter). */
export function extractJson(text: string): unknown {
  const cleaned = text.trim().replace(/^```(?:json)?\s*/i, "").replace(/\s*```$/, "");
  const start = cleaned.indexOf("{");
  const end = cleaned.lastIndexOf("}");
  if (start === -1 || end === -1) throw new Error("no JSON object in reply");
  return JSON.parse(cleaned.slice(start, end + 1));
}
