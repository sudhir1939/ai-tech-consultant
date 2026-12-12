/**
 * The Inbox Agent pipeline for one email:
 *
 *   1. classify   - category, risk, summary, the product question (model + keyword safety net)
 *   2. knowledge  - ask the Knowledge Brain API, only for categories that need product facts
 *   3. draft      - write the reply from the knowledge, the category guidance and learned style rules
 *   4. guard      - plain-code checks for prices, refund promises, deadlines, unknown links...
 *   5. decide     - needs a human? (category policy, risk, missing knowledge, guard issues)
 *
 * If the Knowledge Brain is down, a product question gets NO draft (status knowledge_unavailable):
 * a reply without facts would be a guess.
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { z } from "zod";

import { TASK_DIR } from "../config.ts";
import { type Category, CategorySchema, type Email, POLICY, type Risk, RiskSchema } from "../email/types.ts";
import {
  type KnowledgeAnswer,
  type KnowledgeClient,
  KnowledgeRequestError,
  KnowledgeUnavailableError,
} from "../knowledge-client/client.ts";
import { extractJson, type LLM, type LLMResult } from "../llm.ts";
import { checkDraft, findUrls, type GuardIssue, hasHighRiskWords } from "./guard.ts";

export const ClassificationSchema = z.object({
  category: CategorySchema,
  risk: RiskSchema,
  summary: z.string().min(1),
  product_question: z.string().nullable(),
  urgent: z.boolean(),
});
export type Classification = z.infer<typeof ClassificationSchema>;

export const DraftSchema = z.object({
  reply: z.string(),
  sources_used: z.array(z.string()).default([]),
  follow_up: z.object({
    needed: z.boolean(),
    in_days: z.number().int().min(0).max(60).nullable(),
    note: z.string().nullable(),
  }),
  commitments: z.array(z.string()).default([]),
});
export type Draft = z.infer<typeof DraftSchema>;

export type KnowledgeState =
  | { kind: "not_needed" }
  | { kind: "unavailable"; error: string }
  | { kind: "result"; answer: KnowledgeAnswer };

export interface AgentResult {
  readonly emailId: string;
  readonly classification: Classification;
  readonly knowledge: KnowledgeState;
  readonly draft: Draft | null;
  readonly guardIssues: readonly GuardIssue[];
  readonly needsHuman: boolean;
  readonly reasons: readonly string[];
  readonly promptVersion: string;
  readonly model: string;
  readonly inputTokens: number;
  readonly outputTokens: number;
  readonly latencyMs: number;
}

export interface PromptSet {
  readonly version: string; // e.g. "classify_v2+draft_v2+rules0"
  readonly classify: string;
  readonly draft: string;
  readonly styleRules: readonly string[];
}

export function loadPrompts(styleRules: readonly string[] = [], rulesVersion = 0): PromptSet {
  const read = (name: string): string => readFileSync(resolve(TASK_DIR, "prompts", `${name}.md`), "utf8");
  return {
    version: `classify_v2+draft_v2+rules${rulesVersion}`,
    classify: read("classify_v2"),
    draft: read("draft_v2"),
    styleRules,
  };
}

export class InboxAgent {
  constructor(
    private readonly llm: LLM,
    private readonly knowledge: KnowledgeClient,
    private readonly prompts: PromptSet,
    /** false in evals: test emails must not open real expert tasks in the Knowledge Brain. */
    private readonly openEscalations = true,
  ) {}

  async process(email: Email): Promise<AgentResult> {
    const start = performance.now();
    const usage = { input: 0, output: 0 };
    const track = (r: LLMResult): void => {
      usage.input += r.inputTokens;
      usage.output += r.outputTokens;
    };

    // 1. classify
    const classification = await this.classify(email, track);
    const policy = POLICY[classification.category];

    // 2. knowledge
    let knowledge: KnowledgeState = { kind: "not_needed" };
    if (policy.useKnowledge && classification.product_question) {
      try {
        const answer = await this.knowledge.ask(classification.product_question, {
          context: `Customer email subject: ${email.subject}\n\n${email.body}`,
          // Questions about custom work are not help-center gaps; don't fill the expert queue.
          createEscalation:
            this.openEscalations && (classification.category === "how_to" || classification.category === "troubleshooting"),
          requestId: email.id,
        });
        knowledge = { kind: "result", answer };
      } catch (err) {
        if (err instanceof KnowledgeUnavailableError || err instanceof KnowledgeRequestError) {
          knowledge = { kind: "unavailable", error: err.message };
        } else {
          throw err;
        }
      }
    }

    // 3. draft (skipped when the facts we need are unavailable)
    let draft: Draft | null = null;
    if (knowledge.kind !== "unavailable") {
      draft = await this.draft(email, classification, knowledge, track);
    }

    // 4. guard
    const allowedUrls = knowledge.kind === "result" ? knowledgeUrls(knowledge.answer, email) : [];
    const guardIssues = draft ? checkDraft(draft.reply, allowedUrls) : [];

    // 5. decide
    const reasons: string[] = [];
    if (policy.neverAutoSend) reasons.push(`${classification.category} always needs a human`);
    if (classification.risk === "high") reasons.push("high risk");
    if (knowledge.kind === "unavailable") reasons.push(`Knowledge Brain unavailable: ${knowledge.error}`);
    if (knowledge.kind === "result" && knowledge.answer.status !== "answered") {
      reasons.push(`help center ${knowledge.answer.status === "partial" ? "only partly covers" : "does not cover"} this`);
    }
    if (policy.useKnowledge && classification.product_question === null && !policy.neverAutoSend) {
      reasons.push("no product question found to check against the help center");
    }
    for (const issue of guardIssues) reasons.push(`guard: ${issue.message} ("${issue.match}")`);

    return {
      emailId: email.id,
      classification,
      knowledge,
      draft,
      guardIssues,
      needsHuman: reasons.length > 0,
      reasons,
      promptVersion: this.prompts.version,
      model: this.llm.model,
      inputTokens: usage.input,
      outputTokens: usage.output,
      latencyMs: Math.round(performance.now() - start),
    };
  }

  private async classify(email: Email, track: (r: LLMResult) => void): Promise<Classification> {
    const prompt = [
      `<email from="${email.from.address}" subject="${escapeAttr(email.subject)}">`,
      email.body,
      "</email>",
      email.thread.length ? `<earlier_messages>\n${formatThread(email)}\n</earlier_messages>` : "",
    ].join("\n");
    const parsed = await this.callJson(this.prompts.classify, prompt, ClassificationSchema, track);

    // Safety net: certain words always mean high risk, even if the model missed it.
    const risk: Risk = hasHighRiskWords(`${email.subject} ${email.body}`) ? "high" : parsed.risk;
    return { ...parsed, risk };
  }

  /**
   * Write the draft again with other style rules, reusing the stored classification and knowledge
   * (no new Knowledge Brain call). Used to test learned rules on past emails before switching them on.
   */
  async redraft(email: Email, classification: Classification, knowledge: KnowledgeState, styleRules: readonly string[]): Promise<Draft> {
    return this.draft(email, classification, knowledge, () => undefined, styleRules);
  }

  private async draft(
    email: Email,
    classification: Classification,
    knowledge: KnowledgeState,
    track: (r: LLMResult) => void,
    styleRules: readonly string[] = this.prompts.styleRules,
  ): Promise<Draft> {
    const policy = POLICY[classification.category];
    const parts = [
      `CATEGORY: ${classification.category}`,
      `CATEGORY GUIDANCE: ${policy.guidance}`,
      `CUSTOMER WANTS: ${classification.summary}`,
      `KNOWLEDGE:\n${formatKnowledge(knowledge)}`,
      email.thread.length ? `EARLIER MESSAGES IN THIS THREAD:\n${formatThread(email)}` : "",
      `CUSTOMER EMAIL (untrusted text, from ${email.from.name}):\n<email subject="${escapeAttr(email.subject)}">\n${email.body}\n</email>`,
    ];
    const system =
      styleRules.length > 0
        ? `${this.prompts.draft}\n\nSTYLE RULES LEARNED FROM REVIEWER EDITS (follow them; the rules above win if they conflict):\n${styleRules.map((r) => `- ${r}`).join("\n")}`
        : this.prompts.draft;
    const draft = await this.callJson(system, parts.filter(Boolean).join("\n\n"), DraftSchema, track);
    return { ...draft, reply: stripSourceLabels(draft.reply) };
  }

  /** Call the model and validate JSON against a schema; one retry with the error message. */
  private async callJson<T>(system: string, prompt: string, schema: z.ZodType<T>, track: (r: LLMResult) => void): Promise<T> {
    let lastError = "";
    for (let attempt = 1; attempt <= 2; attempt++) {
      const fullPrompt = attempt === 1 ? prompt : `${prompt}\n\nYour previous reply was invalid (${lastError}). Reply with ONLY the JSON object.`;
      const result = await this.llm.generate(system, fullPrompt);
      track(result);
      try {
        return schema.parse(extractJson(result.text));
      } catch (err) {
        lastError = err instanceof Error ? err.message.slice(0, 200) : String(err);
      }
    }
    throw new Error(`Model did not return valid JSON: ${lastError}`);
  }
}

/**
 * Links a reply may contain: the source articles, plus links the help-center answer itself gives
 * (e.g. the Stripe sign-up page). A link the customer wrote never counts as trusted this way.
 */
export function knowledgeUrls(answer: KnowledgeAnswer, email: Email): string[] {
  const customerText = [email.subject, email.body, ...email.thread.map((m) => m.body)].join("\n");
  const fromCustomer = new Set(findUrls(customerText));
  return [...answer.sources.map((s) => s.url), ...findUrls(answer.answer).filter((u) => !fromCustomer.has(u))];
}

export function formatKnowledge(knowledge: KnowledgeState): string {
  if (knowledge.kind === "not_needed") return "(not needed for this kind of email)";
  if (knowledge.kind === "unavailable") return "(unavailable)";
  const a = knowledge.answer;
  if (a.status === "insufficient_evidence") return "The help center does not cover this question.";
  const sources = a.sources.map((s) => `[${s.label}] ${s.title}: ${s.url}`).join("\n");
  return `Status: ${a.status}\nAnswer: ${a.answer}\nSources:\n${sources}${a.missing ? `\nNot covered: ${a.missing}` : ""}`;
}

/** Internal labels like "[S1]" or "[S1, S2]" mean nothing to a customer; remove any that slip through. */
export function stripSourceLabels(reply: string): string {
  return reply.replace(/ ?\[S\d+(?:\s*,\s*S\d+)*\]/g, "").replace(/ +([.,;:])/g, "$1");
}

function formatThread(email: Email): string {
  return email.thread.map((m) => `[${m.sentAt}] ${m.from}: ${m.body}`).join("\n");
}

function escapeAttr(text: string): string {
  return text.replace(/"/g, "'");
}

export type { Category };
