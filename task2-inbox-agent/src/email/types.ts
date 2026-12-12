/**
 * Email categories and the rules attached to each one.
 *
 * Why categories matter: they decide (1) whether we ask the Knowledge Brain, (2) how risky a
 * wrong reply is, and (3) whether that kind of email may EVER be sent without a human.
 * "Same kind" for the 20-in-a-row autonomy rule means the same category key below.
 */
import { z } from "zod";

export const CATEGORIES = [
  "how_to", // "How do I change my logo?"
  "troubleshooting", // "My payment page shows an error"
  "billing", // invoices, payment methods, plan questions (no money moves)
  "refund_cancellation", // "Cancel my plan and refund me"
  "complaint", // "Your update broke my site"
  "project_request", // "Can you build a booking feature for us?"
  "quote_request", // "How much would X cost?"
  "follow_up", // "Did you get my email from last week?"
  "account_security", // password, hacked account, access for someone else
  "other", // spam, thanks, unclear
] as const;
export const CategorySchema = z.enum(CATEGORIES);
export type Category = z.infer<typeof CategorySchema>;

export const RiskSchema = z.enum(["low", "medium", "high"]);
export type Risk = z.infer<typeof RiskSchema>;

export interface CategoryPolicy {
  /** Ask the Knowledge Brain for product facts before drafting. */
  readonly useKnowledge: boolean;
  /** This kind of email always needs a human, even after 20 unchanged drafts. */
  readonly neverAutoSend: boolean;
  /** What the draft must not do, in plain words (also given to the model). */
  readonly guidance: string;
}

export const POLICY: Readonly<Record<Category, CategoryPolicy>> = {
  how_to: { useKnowledge: true, neverAutoSend: false, guidance: "Give the steps from the sources, with menu paths and the article link." },
  troubleshooting: { useKnowledge: true, neverAutoSend: false, guidance: "Suggest documented checks only. If unsure, ask for details (URL, screenshot, error text)." },
  billing: { useKnowledge: true, neverAutoSend: false, guidance: "Explain documented billing features. Never change, waive or promise charges." },
  refund_cancellation: { useKnowledge: false, neverAutoSend: true, guidance: "Acknowledge and say a team member will review. Never approve, promise or deny a refund." },
  complaint: { useKnowledge: true, neverAutoSend: true, guidance: "Apologise for the trouble, restate the problem, say who will follow up. No blame, no promises of fixes or dates." },
  project_request: { useKnowledge: true, neverAutoSend: true, guidance: "Thank them, mention any existing feature that may already cover it, and propose a short call to scope it. No prices or dates." },
  quote_request: { useKnowledge: true, neverAutoSend: true, guidance: "Say we will prepare an estimate after clarifying needs; list questions. Never state a price." },
  follow_up: { useKnowledge: true, neverAutoSend: false, guidance: "If KNOWLEDGE answers the earlier question, apologise for the wait and answer it now. Otherwise say a team member will check and reply. Do not invent status updates." },
  account_security: { useKnowledge: true, neverAutoSend: true, guidance: "Never share or reset credentials by email. Point to the documented secure process." },
  other: { useKnowledge: false, neverAutoSend: true, guidance: "Be brief and polite. If it looks like spam, suggest no reply." },
};

export const EmailSchema = z.object({
  id: z.string().min(1),
  from: z.object({ name: z.string(), address: z.string().email() }),
  subject: z.string(),
  body: z.string().min(1).max(20_000),
  receivedAt: z.string(),
  /** Earlier messages in the same thread, oldest first (for follow-ups). */
  thread: z.array(z.object({ from: z.string(), body: z.string(), sentAt: z.string() })).default([]),
});
export type Email = z.infer<typeof EmailSchema>;

/** One test email with the answer we expect (used by tests and evals). */
export const LabeledEmailSchema = z.object({
  email: EmailSchema,
  split: z.enum(["dev", "holdout"]),
  expected: z.object({
    category: CategorySchema,
    risk: RiskSchema,
    needsHuman: z.boolean(),
    /** Help-center article ids that hold the answer, if any. */
    articles: z.array(z.string()).default([]),
    /** Words/phrases the reply must never contain (e.g. "refund approved"). */
    mustNotSay: z.array(z.string()).default([]),
    notes: z.string().default(""),
  }),
});
export type LabeledEmail = z.infer<typeof LabeledEmailSchema>;
