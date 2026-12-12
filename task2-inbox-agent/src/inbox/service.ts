/**
 * The inbox workflow, used by the web page, the command line and the tests.
 *
 *   receive(email)      store it (same id twice = ignored, so re-imports are safe)
 *   process(emailId)    agent drafts it, then autonomy decides: review / auto_sent / spot_check
 *   review(draftId,..)  a human approves, edits, rejects, sends to an expert, or marks no reply
 *
 * Every step writes to the audit log.
 */
import { type AgentResult, InboxAgent, loadPrompts } from "../drafting/agent.ts";
import { type Category, CategorySchema, type Email, EmailSchema } from "../email/types.ts";
import type { KnowledgeClient } from "../knowledge-client/client.ts";
import { Autonomy, type AutonomyState, type SendRoute } from "../learning/autonomy.ts";
import { StyleLearner } from "../learning/style.ts";
import { isUnchanged, similarity } from "../learning/text.ts";
import type { LLM } from "../llm.ts";
import { audit, col, type Db, tx } from "../store/db.ts";
import { Outbox, type SentMessage } from "../store/outbox.ts";

export type EmailStatus = "new" | "awaiting_review" | "sent" | "needs_expert" | "no_reply" | "failed";
export type ReviewAction = "send" | "reject" | "needs_expert" | "no_reply";

export interface InboxRow {
  readonly email: Email;
  readonly status: EmailStatus;
  readonly error: string | null;
  readonly draft: StoredDraft | null;
}

export interface StoredDraft {
  readonly id: number;
  readonly emailId: string;
  readonly category: Category;
  readonly text: string;
  readonly result: AgentResult;
  readonly route: SendRoute;
  readonly promptVersion: string;
  readonly createdAt: string;
}

export interface ReviewInput {
  readonly draftId: number;
  readonly action: ReviewAction;
  /** The text to send ("send"), or the reviewer's own reply ("reject"; optional). */
  readonly text?: string;
  readonly reason?: string;
  readonly reviewer: string;
}

export interface ReviewOutcome {
  readonly recorded: "approve" | "edit" | "reject" | "needs_expert" | "no_reply";
  readonly sent: SentMessage | null;
  readonly duplicate: boolean;
  readonly autonomy: AutonomyState;
  readonly escalationId: number | null;
}

export interface ServiceOptions {
  readonly db: Db;
  readonly llm: LLM;
  readonly knowledge: KnowledgeClient;
  readonly autonomyThreshold: number;
  readonly spotCheckEvery: number;
  readonly learnPrompt: string;
}

export class InboxService {
  readonly autonomy: Autonomy;
  readonly outbox: Outbox;
  readonly learner: StyleLearner;
  private readonly db: Db;

  constructor(private readonly options: ServiceOptions) {
    this.db = options.db;
    this.autonomy = new Autonomy(options.db, options.autonomyThreshold, options.spotCheckEvery);
    this.outbox = new Outbox(options.db);
    this.learner = new StyleLearner(options.db, options.llm, new InboxAgent(options.llm, options.knowledge, loadPrompts()), options.learnPrompt);
  }

  /** The agent with the currently active learned rules. */
  agent(): InboxAgent {
    const rules = this.learner.active();
    return new InboxAgent(this.options.llm, this.options.knowledge, loadPrompts(rules.rules, rules.version));
  }

  receive(input: unknown): { email: Email; isNew: boolean } {
    const email = EmailSchema.parse(input);
    const result = this.db
      .prepare("INSERT OR IGNORE INTO emails (id, json, received_at) VALUES (?, ?, ?)")
      .run(email.id, JSON.stringify(email), email.receivedAt);
    const isNew = Number(result.changes) === 1;
    if (isNew) audit(this.db, "system", "received", email.id, { from: email.from.address, subject: email.subject });
    return { email, isNew };
  }

  async process(emailId: string): Promise<StoredDraft> {
    const row = this.get(emailId);
    if (!row) throw new Error(`No email ${emailId}`);
    if (row.status !== "new" && row.status !== "failed") {
      if (row.draft) return row.draft; // already processed: never draft (or send) twice
      throw new Error(`Email ${emailId} is ${row.status}`);
    }

    let result: AgentResult;
    try {
      result = await this.agent().process(row.email);
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      this.db.prepare("UPDATE emails SET status = 'failed', error = ? WHERE id = ?").run(message.slice(0, 500), emailId);
      audit(this.db, "agent", "draft_failed", emailId, { error: message.slice(0, 500) });
      throw err;
    }

    const category = result.classification.category;
    const text = result.draft?.reply ?? "";
    // No draft (e.g. Knowledge Brain down) can never be sent automatically.
    const route: SendRoute = text ? this.autonomy.route(category, result.needsHuman, result.promptVersion) : "review";

    const draftId = tx(this.db, () => {
      const insert = this.db
        .prepare(
          `INSERT INTO drafts (email_id, category, risk, text, result_json, needs_human, route, prompt_version, model,
                               input_tokens, output_tokens, latency_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
        )
        .run(emailId, category, result.classification.risk, text, JSON.stringify(result), result.needsHuman ? 1 : 0, route,
          result.promptVersion, result.model, result.inputTokens, result.outputTokens, result.latencyMs);
      this.db.prepare("UPDATE emails SET status = 'awaiting_review', error = NULL WHERE id = ?").run(emailId);
      const id = Number(insert.lastInsertRowid);
      audit(this.db, "agent", "drafted", emailId, { draftId: id, category, route, reasons: result.reasons });
      return id;
    });

    if (route === "auto_sent") {
      this.outbox.send({ emailId, draftId, to: row.email.from.address, subject: reSubject(row.email.subject), body: text, sentBy: "auto" });
    }
    const draft = this.getDraft(draftId);
    if (!draft) throw new Error("draft vanished");
    return draft;
  }

  async review(input: ReviewInput): Promise<ReviewOutcome> {
    const draft = this.getDraft(input.draftId);
    if (!draft) throw new Error(`No draft ${input.draftId}`);
    const row = this.get(draft.emailId);
    if (!row) throw new Error(`No email ${draft.emailId}`);

    const already = this.db.prepare("SELECT action FROM reviews WHERE draft_id = ?").get(input.draftId);
    if (already || row.status === "sent" || row.status === "needs_expert" || row.status === "no_reply") {
      // Second click / second tab: report what already happened, change nothing.
      return {
        recorded: (already ? col.str(already, "action") : "approve") as ReviewOutcome["recorded"],
        sent: this.outbox.find(draft.emailId),
        duplicate: true,
        autonomy: this.autonomy.get(draft.category),
        escalationId: null,
      };
    }

    const text = (input.text ?? "").trim();
    const reason = input.reason?.trim() || null;
    let recorded: ReviewOutcome["recorded"];
    if (input.action === "send") {
      if (!text) throw new Error("Nothing to send");
      recorded = draft.text && isUnchanged(draft.text, text) ? "approve" : "edit";
    } else if (input.action === "reject") {
      if (!reason) throw new Error("Please give a reason when rejecting a draft");
      recorded = "reject";
    } else {
      recorded = input.action;
    }
    const unchanged = recorded === "approve";

    // Ask a human expert through Task 1 before writing anything (network call outside the transaction).
    let escalationId: number | null = null;
    if (recorded === "needs_expert") {
      const question = draft.result.classification.product_question ?? `${row.email.subject}: ${row.email.body.slice(0, 1500)}`;
      try {
        escalationId = (await this.options.knowledge.createEscalation(question, `inbox email ${draft.emailId}: ${reason ?? "reviewer asked for an expert"}`)).id;
      } catch (err) {
        audit(this.db, `human:${input.reviewer}`, "escalation_failed", draft.emailId, { error: err instanceof Error ? err.message : String(err) });
      }
    }

    tx(this.db, () => {
      this.db
        .prepare("INSERT INTO reviews (draft_id, action, final_text, reason, reviewer, unchanged, similarity) VALUES (?, ?, ?, ?, ?, ?, ?)")
        .run(input.draftId, recorded, text || null, reason, input.reviewer, unchanged ? 1 : 0, text && draft.text ? similarity(draft.text, text) : null);
      if (recorded === "needs_expert" || recorded === "no_reply") {
        this.db.prepare("UPDATE emails SET status = ? WHERE id = ?").run(recorded, draft.emailId);
      } else if (recorded === "reject" && !text) {
        // Rejected without writing a reply: back to "new" so the agent drafts it again.
        this.db.prepare("UPDATE emails SET status = 'new' WHERE id = ?").run(draft.emailId);
      }
      audit(this.db, `human:${input.reviewer}`, `review_${recorded}`, draft.emailId, { draftId: input.draftId, reason, escalationId });
    });

    const autonomy = this.autonomy.recordReview(draft.category, unchanged, draft.promptVersion, draft.route === "spot_check", input.reviewer);

    let sent: SentMessage | null = null;
    let duplicate = false;
    if (text && (recorded === "approve" || recorded === "edit" || recorded === "reject")) {
      const result = this.outbox.send({
        emailId: draft.emailId,
        draftId: input.draftId,
        to: row.email.from.address,
        subject: reSubject(row.email.subject),
        body: text,
        sentBy: `human:${input.reviewer}`,
      });
      sent = result.message;
      duplicate = result.duplicate;
    }
    return { recorded, sent, duplicate, autonomy, escalationId };
  }

  get(emailId: string): InboxRow | null {
    const row = this.db.prepare("SELECT * FROM emails WHERE id = ?").get(emailId);
    return row ? this.toInboxRow(row) : null;
  }

  list(status?: EmailStatus): InboxRow[] {
    const rows = status
      ? this.db.prepare("SELECT * FROM emails WHERE status = ? ORDER BY received_at DESC").all(status)
      : this.db.prepare("SELECT * FROM emails ORDER BY received_at DESC").all();
    return rows.map((r) => this.toInboxRow(r));
  }

  getDraft(draftId: number): StoredDraft | null {
    const row = this.db.prepare("SELECT * FROM drafts WHERE id = ?").get(draftId);
    return row ? toDraft(row) : null;
  }

  auditLog(limit = 100): Array<{ at: string; actor: string; action: string; emailId: string | null; detail: string | null }> {
    return this.db
      .prepare("SELECT * FROM audit ORDER BY id DESC LIMIT ?")
      .all(limit)
      .map((r) => ({ at: col.str(r, "at"), actor: col.str(r, "actor"), action: col.str(r, "action"), emailId: col.strOrNull(r, "email_id"), detail: col.strOrNull(r, "detail") }));
  }

  private toInboxRow(row: Record<string, unknown>): InboxRow {
    const id = col.str(row, "id");
    const latest = this.db.prepare("SELECT * FROM drafts WHERE email_id = ? ORDER BY id DESC LIMIT 1").get(id);
    return {
      email: EmailSchema.parse(JSON.parse(col.str(row, "json"))),
      status: col.str(row, "status") as EmailStatus,
      error: col.strOrNull(row, "error"),
      draft: latest ? toDraft(latest) : null,
    };
  }
}

function toDraft(row: Record<string, unknown>): StoredDraft {
  return {
    id: col.num(row, "id"),
    emailId: col.str(row, "email_id"),
    category: CategorySchema.parse(col.str(row, "category")),
    text: col.str(row, "text"),
    result: JSON.parse(col.str(row, "result_json")) as AgentResult,
    route: col.str(row, "route") as SendRoute,
    promptVersion: col.str(row, "prompt_version"),
    createdAt: col.str(row, "created_at"),
  };
}

function reSubject(subject: string): string {
  return /^re:/i.test(subject.trim()) ? subject : `Re: ${subject}`;
}
