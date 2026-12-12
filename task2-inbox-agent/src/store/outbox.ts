/**
 * Simulated sending. No real email ever leaves this machine: "sent" means a row in the outbox
 * table (shown on the Outbox page). A real mail provider would plug in behind `send()`.
 *
 * Duplicate protection: outbox.email_id is UNIQUE, and the insert + status change happen in one
 * transaction. Two clicks, two browser tabs, or a crash-and-retry can never send twice: the second
 * attempt finds the first row and returns it with duplicate = true.
 */
import { audit, col, type Db, tx } from "./db.ts";

export interface SentMessage {
  readonly id: number;
  readonly emailId: string;
  readonly draftId: number | null;
  readonly to: string;
  readonly subject: string;
  readonly body: string;
  readonly sentBy: string;
  readonly sentAt: string;
}

export interface SendRequest {
  readonly emailId: string;
  readonly draftId: number | null;
  readonly to: string;
  readonly subject: string;
  readonly body: string;
  readonly sentBy: string; // "auto" or "human:<name>"
}

export class Outbox {
  constructor(private readonly db: Db) {}

  send(request: SendRequest): { message: SentMessage; duplicate: boolean } {
    if (request.body.trim().length === 0) throw new Error("Refusing to send an empty reply");
    return tx(this.db, () => {
      const existing = this.find(request.emailId);
      if (existing) {
        audit(this.db, request.sentBy, "duplicate_send_blocked", request.emailId, { firstSentAt: existing.sentAt });
        return { message: existing, duplicate: true };
      }
      this.db
        .prepare("INSERT INTO outbox (email_id, draft_id, to_address, subject, body, sent_by) VALUES (?, ?, ?, ?, ?, ?)")
        .run(request.emailId, request.draftId, request.to, request.subject, request.body, request.sentBy);
      this.db.prepare("UPDATE emails SET status = 'sent' WHERE id = ?").run(request.emailId);
      audit(this.db, request.sentBy, "sent", request.emailId, { draftId: request.draftId, chars: request.body.length });
      const message = this.find(request.emailId);
      if (!message) throw new Error("send failed");
      return { message, duplicate: false };
    });
  }

  find(emailId: string): SentMessage | null {
    const row = this.db.prepare("SELECT * FROM outbox WHERE email_id = ?").get(emailId);
    return row ? toMessage(row) : null;
  }

  list(limit = 200): SentMessage[] {
    return this.db.prepare("SELECT * FROM outbox ORDER BY id DESC LIMIT ?").all(limit).map(toMessage);
  }
}

function toMessage(row: Record<string, unknown>): SentMessage {
  return {
    id: col.num(row, "id"),
    emailId: col.str(row, "email_id"),
    draftId: row["draft_id"] == null ? null : col.num(row, "draft_id"),
    to: col.str(row, "to_address"),
    subject: col.str(row, "subject"),
    body: col.str(row, "body"),
    sentBy: col.str(row, "sent_by"),
    sentAt: col.str(row, "sent_at"),
  };
}
