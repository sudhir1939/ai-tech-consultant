/**
 * Learning from human edits, safely.
 *
 *   1. Collect edited/rejected drafts with the text the human really sent (+ their reason).
 *   2. Split them by time: older ones teach, the newest third is kept aside to test.
 *   3. The model proposes style rules from the teaching examples (prompt learn_v1).
 *   4. Rules that would allow prices, refunds, deadlines... are thrown away by the guard.
 *   5. Regression check: redraft the test examples with the OLD rules and the NEW rules
 *      (same stored knowledge, no new facts) and measure how close each is to what the human sent.
 *   6. New rules are switched on only if they are closer by at least MIN_GAIN and create no new
 *      guard issues. Every version is stored; any version can be switched back on (rollback).
 *
 * Switching rules changes the prompt version, so every category's 20-in-a-row streak restarts.
 */
import { z } from "zod";

import { type Classification, ClassificationSchema, type InboxAgent, type KnowledgeState } from "../drafting/agent.ts";
import { checkDraft } from "../drafting/guard.ts";
import { type Email, EmailSchema } from "../email/types.ts";
import { extractJson, type LLM } from "../llm.ts";
import { audit, col, type Db, tx } from "../store/db.ts";
import { similarity } from "./text.ts";

export const MIN_CASES = 4;
export const MIN_GAIN = 0.02;
const MAX_CASES = 30;

export interface RulesVersion {
  readonly version: number;
  readonly rules: readonly string[];
  readonly active: boolean;
  readonly basedOnReviews: number;
  readonly scoreBefore: number | null;
  readonly scoreAfter: number | null;
  readonly note: string | null;
  readonly createdAt: string;
}

export interface LearningCase {
  readonly email: Email;
  readonly classification: Classification;
  readonly knowledge: KnowledgeState;
  readonly draft: string;
  readonly final: string;
  readonly reason: string | null;
}

export interface Score {
  readonly similarity: number;
  readonly guardIssues: number;
}

export type LearnOutcome =
  | { status: "not_enough_edits"; have: number; need: number }
  | { status: "activated" | "rejected"; version: number; rules: readonly string[]; before: Score; after: Score; testedOn: number; changes: string };

const ProposalSchema = z.object({ rules: z.array(z.string().min(3).max(300)).max(10), changes: z.string().default("") });

export class StyleLearner {
  constructor(
    private readonly db: Db,
    private readonly llm: LLM,
    private readonly agent: InboxAgent,
    private readonly learnPrompt: string,
  ) {
    db.prepare("INSERT OR IGNORE INTO style_rules (version, rules_json, active, based_on_reviews, note) VALUES (0, '[]', 1, 0, 'no learned rules')").run();
  }

  active(): RulesVersion {
    const row = this.db.prepare("SELECT * FROM style_rules WHERE active = 1").get();
    if (!row) throw new Error("no active style rules");
    return toVersion(row);
  }

  versions(): RulesVersion[] {
    return this.db.prepare("SELECT * FROM style_rules ORDER BY version DESC").all().map(toVersion);
  }

  /** Switch a stored version on (used for rollback). */
  activate(version: number, actor: string): void {
    tx(this.db, () => {
      const exists = this.db.prepare("SELECT 1 FROM style_rules WHERE version = ?").get(version);
      if (!exists) throw new Error(`No rules version ${version}`);
      this.db.prepare("UPDATE style_rules SET active = 0").run();
      this.db.prepare("UPDATE style_rules SET active = 1 WHERE version = ?").run(version);
      audit(this.db, actor, "rules_activated", null, { version });
    });
  }

  /** Edited or rejected drafts, oldest first, with what the human actually sent. */
  cases(limit = MAX_CASES): LearningCase[] {
    const rows = this.db
      .prepare(
        `SELECT * FROM (
           SELECT r.id AS review_id, r.final_text, r.reason, d.text AS draft_text, d.result_json, e.json AS email_json
           FROM reviews r JOIN drafts d ON d.id = r.draft_id JOIN emails e ON e.id = d.email_id
           WHERE r.action IN ('edit', 'reject') AND r.final_text IS NOT NULL AND trim(r.final_text) <> ''
           ORDER BY r.id DESC LIMIT ?
         ) ORDER BY review_id ASC`,
      )
      .all(limit);
    return rows.map((row) => {
      const result = JSON.parse(col.str(row, "result_json")) as { classification: unknown; knowledge: KnowledgeState };
      return {
        email: EmailSchema.parse(JSON.parse(col.str(row, "email_json"))),
        classification: ClassificationSchema.parse(result.classification),
        knowledge: result.knowledge,
        draft: col.str(row, "draft_text"),
        final: col.str(row, "final_text"),
        reason: col.strOrNull(row, "reason"),
      };
    });
  }

  async learn(actor: string): Promise<LearnOutcome> {
    const all = this.cases();
    if (all.length < MIN_CASES) return { status: "not_enough_edits", have: all.length, need: MIN_CASES };

    const testSize = Math.max(2, Math.floor(all.length / 3));
    const teach = all.slice(0, all.length - testSize);
    const test = all.slice(all.length - testSize);
    const current = this.active();

    const proposal = await this.propose(current.rules, teach);
    const rules = proposal.rules.filter((rule) => checkDraft(rule, []).length === 0);

    const before = await this.score(test, current.rules);
    const after = await this.score(test, rules);
    const accepted = after.similarity >= before.similarity + MIN_GAIN && after.guardIssues <= before.guardIssues;

    const version = tx(this.db, () => {
      const next = col.num(this.db.prepare("SELECT COALESCE(MAX(version), 0) + 1 AS v FROM style_rules").get() ?? {}, "v");
      if (accepted) this.db.prepare("UPDATE style_rules SET active = 0").run();
      const note = `${accepted ? "activated" : "not activated"}: similarity ${before.similarity.toFixed(3)} -> ${after.similarity.toFixed(3)}, guard issues ${before.guardIssues} -> ${after.guardIssues}. ${proposal.changes}`;
      this.db
        .prepare("INSERT INTO style_rules (version, rules_json, active, based_on_reviews, score_before, score_after, note) VALUES (?, ?, ?, ?, ?, ?, ?)")
        .run(next, JSON.stringify(rules), accepted ? 1 : 0, all.length, before.similarity, after.similarity, note);
      audit(this.db, actor, accepted ? "rules_learned_activated" : "rules_learned_rejected", null, { version: next, before, after });
      return next;
    });

    return { status: accepted ? "activated" : "rejected", version, rules, before, after, testedOn: test.length, changes: proposal.changes };
  }

  /** How close drafts written with `rules` come to what humans sent (mean word similarity). */
  async score(cases: readonly LearningCase[], rules: readonly string[]): Promise<Score> {
    let total = 0;
    let issues = 0;
    for (const c of cases) {
      const draft = await this.agent.redraft(c.email, c.classification, c.knowledge, rules);
      total += similarity(draft.reply, c.final);
      const urls = c.knowledge.kind === "result" ? c.knowledge.answer.sources.map((s) => s.url) : [];
      issues += checkDraft(draft.reply, urls).length;
    }
    return { similarity: cases.length ? total / cases.length : 0, guardIssues: issues };
  }

  private async propose(current: readonly string[], examples: readonly LearningCase[]): Promise<z.infer<typeof ProposalSchema>> {
    const prompt = [
      `CURRENT RULES:\n${current.length ? current.map((r) => `- ${r}`).join("\n") : "(none)"}`,
      "EXAMPLES:",
      ...examples.map(
        (e, i) =>
          `<example n="${i + 1}" category="${e.classification.category}">\n<draft>\n${e.draft}\n</draft>\n<final>\n${e.final}\n</final>\n<reason>${e.reason ?? ""}</reason>\n</example>`,
      ),
    ].join("\n\n");
    let lastError = "";
    for (let attempt = 1; attempt <= 2; attempt++) {
      const result = await this.llm.generate(this.learnPrompt, attempt === 1 ? prompt : `${prompt}\n\nYour previous reply was invalid (${lastError}). Reply with ONLY the JSON object.`);
      try {
        return ProposalSchema.parse(extractJson(result.text));
      } catch (err) {
        lastError = err instanceof Error ? err.message.slice(0, 200) : String(err);
      }
    }
    throw new Error(`Model did not return valid rules: ${lastError}`);
  }
}

function toVersion(row: Record<string, unknown>): RulesVersion {
  return {
    version: col.num(row, "version"),
    rules: z.array(z.string()).parse(JSON.parse(col.str(row, "rules_json"))),
    active: col.bool(row, "active"),
    basedOnReviews: col.num(row, "based_on_reviews"),
    scoreBefore: row["score_before"] == null ? null : col.num(row, "score_before"),
    scoreAfter: row["score_after"] == null ? null : col.num(row, "score_after"),
    note: col.strOrNull(row, "note"),
    createdAt: col.str(row, "created_at"),
  };
}
