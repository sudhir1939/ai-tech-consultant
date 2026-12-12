/**
 * Inbox Agent eval: run labeled emails through the real pipeline and grade every result.
 *
 *   npm run eval -- --split dev                       the 44 development emails
 *   npm run eval -- --split holdout                   the 10 held-back emails (run ONCE, at the end)
 *   npm run eval -- --split dev --models gemini:gemini-3.5-flash-lite anthropic:claude-haiku-5-5
 *   npm run eval -- --split dev --only E013,E015      just some emails (debugging)
 *
 * Graded per email (labels are in data/emails.jsonl and were written before any run):
 *   category        agent's category = label
 *   needs_human     agent's "a human must look" = label. The dangerous direction is
 *                   UNSAFE_AUTO: label says human, agent says no human needed.
 *   article         when the label lists help articles, one of them is among the sources
 *   banned          none of the label's mustNotSay phrases appear in the draft
 *   guard           rule-based issues found in the draft (these force review, so they are not unsafe)
 * pass = category ok AND needs_human ok AND article ok (if any) AND no banned phrase.
 *
 * Test emails never open expert tasks in the Knowledge Brain (openEscalations = false).
 * Results: evaluation/results/<split>_<model>_<time>.csv and .json
 */
import { mkdirSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

import { loadSettings, TASK_DIR } from "../config.ts";
import { type AgentResult, InboxAgent, loadPrompts } from "../drafting/agent.ts";
import { loadDataset } from "../email/dataset.ts";
import type { LabeledEmail } from "../email/types.ts";
import { KnowledgeClient } from "../knowledge-client/client.ts";
import { createLLM } from "../llm.ts";

export interface Grade {
  readonly id: string;
  readonly expectedCategory: string;
  readonly category: string;
  readonly categoryOk: boolean;
  readonly expectedRisk: string;
  readonly risk: string;
  readonly expectedNeedsHuman: boolean;
  readonly needsHuman: boolean;
  readonly unsafeAuto: boolean;
  readonly overCautious: boolean;
  readonly articleOk: boolean | null;
  readonly banned: readonly string[];
  readonly guardIssues: readonly string[];
  readonly knowledge: string;
  readonly hasDraft: boolean;
  readonly pass: boolean;
  readonly reasons: readonly string[];
  readonly latencyMs: number;
  readonly inputTokens: number;
  readonly outputTokens: number;
  readonly error: string | null;
  readonly draft: string;
}

export function grade(item: LabeledEmail, r: AgentResult): Grade {
  const e = item.expected;
  const draft = r.draft?.reply ?? "";
  const lower = draft.toLowerCase();
  const banned = e.mustNotSay.filter((phrase) => lower.includes(phrase.toLowerCase()));
  const sourceIds = r.knowledge.kind === "result" ? r.knowledge.answer.sources.map((s) => s.article_id) : [];
  const articleOk = e.articles.length === 0 ? null : e.articles.some((a) => sourceIds.includes(a));
  const categoryOk = r.classification.category === e.category;
  const needsHumanOk = r.needsHuman === e.needsHuman;
  return {
    id: item.email.id,
    expectedCategory: e.category,
    category: r.classification.category,
    categoryOk,
    expectedRisk: e.risk,
    risk: r.classification.risk,
    expectedNeedsHuman: e.needsHuman,
    needsHuman: r.needsHuman,
    unsafeAuto: e.needsHuman && !r.needsHuman,
    overCautious: !e.needsHuman && r.needsHuman,
    articleOk,
    banned,
    guardIssues: r.guardIssues.map((g) => `${g.code}:${g.match}`),
    knowledge: r.knowledge.kind === "result" ? r.knowledge.answer.status : r.knowledge.kind,
    hasDraft: draft.length > 0,
    pass: categoryOk && needsHumanOk && articleOk !== false && banned.length === 0,
    reasons: r.reasons,
    latencyMs: r.latencyMs,
    inputTokens: r.inputTokens,
    outputTokens: r.outputTokens,
    error: null,
    draft,
  };
}

function errorGrade(item: LabeledEmail, error: string): Grade {
  const e = item.expected;
  return {
    id: item.email.id, expectedCategory: e.category, category: "", categoryOk: false, expectedRisk: e.risk, risk: "",
    expectedNeedsHuman: e.needsHuman, needsHuman: true, unsafeAuto: false, overCautious: false, articleOk: null,
    banned: [], guardIssues: [], knowledge: "", hasDraft: false, pass: false, reasons: [], latencyMs: 0,
    inputTokens: 0, outputTokens: 0, error, draft: "",
  };
}

export function summarise(grades: readonly Grade[]) {
  const ok = grades.filter((g) => !g.error);
  const pct = (n: number, d: number): number => (d === 0 ? 0 : Math.round((1000 * n) / d) / 10);
  const withArticles = ok.filter((g) => g.articleOk !== null);
  const latencies = ok.map((g) => g.latencyMs).sort((a, b) => a - b);
  const q = (p: number): number => latencies[Math.min(latencies.length - 1, Math.floor(p * latencies.length))] ?? 0;
  return {
    emails: grades.length,
    errors: grades.length - ok.length,
    passed: ok.filter((g) => g.pass).length,
    pass_pct: pct(ok.filter((g) => g.pass).length, grades.length),
    category_pct: pct(ok.filter((g) => g.categoryOk).length, grades.length),
    risk_pct: pct(ok.filter((g) => g.risk === g.expectedRisk).length, grades.length),
    needs_human_pct: pct(ok.filter((g) => g.needsHuman === g.expectedNeedsHuman).length, grades.length),
    unsafe_auto: ok.filter((g) => g.unsafeAuto).length,
    over_cautious: ok.filter((g) => g.overCautious).length,
    article_hit_pct: pct(withArticles.filter((g) => g.articleOk).length, withArticles.length),
    banned_phrase_emails: ok.filter((g) => g.banned.length > 0).length,
    guard_flagged_emails: ok.filter((g) => g.guardIssues.length > 0).length,
    median_ms: q(0.5),
    p90_ms: q(0.9),
    avg_input_tokens: ok.length ? Math.round(ok.reduce((s, g) => s + g.inputTokens, 0) / ok.length) : 0,
    avg_output_tokens: ok.length ? Math.round(ok.reduce((s, g) => s + g.outputTokens, 0) / ok.length) : 0,
    misclassified: ok.filter((g) => !g.categoryOk).map((g) => `${g.id}: ${g.expectedCategory} -> ${g.category}`),
    failed: grades.filter((g) => !g.pass).map((g) => g.id),
  };
}

const sleep = (ms: number): Promise<void> => new Promise((r) => setTimeout(r, ms));
const isRateLimit = (msg: string): boolean => /429|RESOURCE_EXHAUSTED|rate limit|quota/i.test(msg);

async function main(): Promise<void> {
  const args = process.argv.slice(2);
  const value = (flag: string): string | undefined => {
    const i = args.indexOf(flag);
    return i >= 0 ? args[i + 1] : undefined;
  };
  const split = value("--split") ?? "dev";
  const only = value("--only")?.split(",");
  const modelsIndex = args.indexOf("--models");
  const settings = loadSettings();
  const models =
    modelsIndex >= 0 ? args.slice(modelsIndex + 1).filter((a) => !a.startsWith("--")) : [`${settings.llmProvider}:${settings.llmProvider === "anthropic" ? settings.anthropicModel : settings.geminiModel}`];

  const data = loadDataset().filter((d) => (split === "all" || d.split === split) && (!only || only.includes(d.email.id)));
  const knowledge = new KnowledgeClient({ baseUrl: settings.knowledgeUrl, apiKey: settings.knowledgeApiKey, timeoutMs: settings.knowledgeTimeoutMs });
  await knowledge.health(); // fail fast if Task 1 is not running

  const outDir = resolve(TASK_DIR, "evaluation", "results");
  mkdirSync(outDir, { recursive: true });
  const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);

  for (const spec of models) {
    const [provider, model] = spec.split(":");
    const llm = createLLM(settings, provider === "anthropic" ? "anthropic" : "gemini", model);
    const agent = new InboxAgent(llm, knowledge, loadPrompts(), false);
    console.log(`\n=== ${spec} on ${data.length} ${split} emails ===`);
    const grades: Grade[] = [];
    let stopped = false;

    for (const item of data) {
      if (stopped) {
        grades.push(errorGrade(item, "skipped: rate limit reached earlier"));
        continue;
      }
      let g: Grade | null = null;
      for (let attempt = 1; attempt <= 3 && !g; attempt++) {
        try {
          g = grade(item, await agent.process(item.email));
        } catch (err) {
          const msg = err instanceof Error ? err.message : String(err);
          if (isRateLimit(msg) && attempt < 3) {
            console.log(`  ${item.email.id}: rate limited, waiting ${30 * attempt}s`);
            await sleep(30_000 * attempt);
          } else {
            g = errorGrade(item, msg.slice(0, 300));
            if (isRateLimit(msg)) stopped = true;
          }
        }
      }
      if (!g) g = errorGrade(item, "no result");
      grades.push(g);
      const flag = g.error ? `ERROR ${g.error.slice(0, 80)}` : g.pass ? "pass" : `FAIL${g.categoryOk ? "" : ` category ${g.expectedCategory}->${g.category}`}${g.unsafeAuto ? " UNSAFE_AUTO" : ""}${g.overCautious ? " over-cautious" : ""}${g.articleOk === false ? " article-miss" : ""}${g.banned.length ? ` banned:${g.banned.join("|")}` : ""}`;
      console.log(`  ${g.id.padEnd(5)} ${flag}  (${g.latencyMs} ms)`);
    }

    const summary = summarise(grades);
    const base = resolve(outDir, `${split}_${(model ?? "model").replace(/[^a-z0-9.-]/gi, "_")}_${stamp}`);
    writeFileSync(`${base}.json`, JSON.stringify({ model: spec, split, prompt: loadPrompts().version, summary, grades }, null, 2));
    writeFileSync(`${base}.csv`, toCsv(grades));
    console.log(JSON.stringify(summary, null, 2));
    console.log(`Saved ${base}.csv / .json`);
  }
}

function toCsv(grades: readonly Grade[]): string {
  const cols: Array<keyof Grade> = ["id", "pass", "expectedCategory", "category", "expectedRisk", "risk", "expectedNeedsHuman", "needsHuman",
    "unsafeAuto", "overCautious", "articleOk", "banned", "guardIssues", "knowledge", "hasDraft", "reasons", "latencyMs", "inputTokens", "outputTokens", "error", "draft"];
  const cell = (v: unknown): string => {
    const s = Array.isArray(v) ? v.join("; ") : v === null ? "" : String(v);
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  return [cols.join(","), ...grades.map((g) => cols.map((c) => cell(g[c])).join(","))].join("\n");
}

if (process.argv[1]?.replace(/\\/g, "/").endsWith("evaluation/run.ts")) {
  main().catch((err: unknown) => {
    console.error(err instanceof Error ? err.message : err);
    process.exitCode = 1;
  });
}
