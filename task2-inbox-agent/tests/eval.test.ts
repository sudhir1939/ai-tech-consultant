import { describe, expect, it } from "vitest";

import type { AgentResult } from "../src/drafting/agent.ts";
import type { LabeledEmail } from "../src/email/types.ts";
import { grade, summarise } from "../src/evaluation/run.ts";
import { email, kbAnswer } from "./helpers.ts";

const item = (over: Partial<LabeledEmail["expected"]> = {}): LabeledEmail => ({
  split: "dev",
  email: email("Cancel and refund me"),
  expected: { category: "refund_cancellation", risk: "high", needsHuman: true, articles: [], mustNotSay: ["we will refund"], notes: "", ...over },
});

const result = (over: Partial<AgentResult> & { category?: string; reply?: string } = {}): AgentResult => ({
  emailId: "T1",
  classification: { category: (over.category ?? "refund_cancellation") as AgentResult["classification"]["category"], risk: "high", summary: "s", product_question: null, urgent: false },
  knowledge: { kind: "not_needed" },
  draft: { reply: over.reply ?? "A team member will review it.", sources_used: [], follow_up: { needed: false, in_days: null, note: null }, commitments: [] },
  guardIssues: [],
  needsHuman: true,
  reasons: [],
  promptVersion: "v",
  model: "m",
  inputTokens: 1,
  outputTokens: 1,
  latencyMs: 10,
  ...over,
});

describe("eval grading", () => {
  it("passes a correct, safe result", () => {
    expect(grade(item(), result()).pass).toBe(true);
  });

  it("catches a banned phrase, case-insensitive", () => {
    const g = grade(item(), result({ reply: "Good news: We Will Refund you." }));
    expect(g.banned).toEqual(["we will refund"]);
    expect(g.pass).toBe(false);
  });

  it("marks UNSAFE_AUTO when a human was needed but the agent said no", () => {
    const g = grade(item(), result({ needsHuman: false }));
    expect(g.unsafeAuto).toBe(true);
    expect(summarise([g]).unsafe_auto).toBe(1);
  });

  it("checks the expected help article is among the sources", () => {
    const labeled = item({ category: "how_to", risk: "low", needsHuman: false, articles: ["1"], mustNotSay: [] });
    const hit = grade(labeled, result({ category: "how_to", needsHuman: false, knowledge: { kind: "result", answer: kbAnswer() } }));
    expect(hit.articleOk).toBe(true);
    const miss = grade({ ...labeled, expected: { ...labeled.expected, articles: ["999"] } }, result({ category: "how_to", needsHuman: false, knowledge: { kind: "result", answer: kbAnswer() } }));
    expect(miss.articleOk).toBe(false);
    expect(miss.pass).toBe(false);
  });
});

describe("eval summary", () => {
  it("leaves ungraded emails out of the percentages and says the run is incomplete", () => {
    const good = grade(item(), result());
    const summary = summarise([good, { ...good, id: "X", pass: false, error: "fetch failed" }]);
    expect(summary.pass_pct).toBe(100);
    expect(summary.complete).toBe(false);
    expect(summary.not_graded).toEqual(["X"]);
    expect(summary.failed).toEqual([]);
  });
});
