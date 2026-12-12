/**
 * The Inbox Agent's own database (Node's built-in SQLite). Task 2 never touches Task 1's database.
 *
 *   emails          every incoming email and where it is in the flow
 *   drafts          every draft the agent wrote (kept forever: this is the learning data)
 *   reviews         what the human did with each draft: approve / edit / reject / needs_expert / no_reply
 *   outbox          the simulated "sent" mailbox. UNIQUE(email_id) makes a double send impossible
 *   autonomy        per category: unchanged-in-a-row streak, autonomous or not, spot-check counter
 *   style_rules     versioned writing rules learned from edits (one active version at a time)
 *   audit           append-only log of every action, by whom, and why
 */
import { mkdirSync } from "node:fs";
import { dirname } from "node:path";
import { DatabaseSync } from "node:sqlite";

const SCHEMA = `
CREATE TABLE IF NOT EXISTS emails (
  id TEXT PRIMARY KEY,
  json TEXT NOT NULL,
  received_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'new',   -- new | awaiting_review | sent | needs_expert | no_reply | failed
  error TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email_id TEXT NOT NULL REFERENCES emails(id),
  category TEXT NOT NULL,
  risk TEXT NOT NULL,
  text TEXT NOT NULL,
  result_json TEXT NOT NULL,
  needs_human INTEGER NOT NULL,
  route TEXT NOT NULL,                  -- review | auto_sent | spot_check
  prompt_version TEXT NOT NULL,
  model TEXT NOT NULL,
  input_tokens INTEGER NOT NULL,
  output_tokens INTEGER NOT NULL,
  latency_ms INTEGER NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  draft_id INTEGER NOT NULL UNIQUE REFERENCES drafts(id),
  action TEXT NOT NULL,                 -- approve | edit | reject | needs_expert | no_reply
  final_text TEXT,
  reason TEXT,
  reviewer TEXT NOT NULL,
  unchanged INTEGER NOT NULL,
  similarity REAL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email_id TEXT NOT NULL UNIQUE REFERENCES emails(id),
  draft_id INTEGER REFERENCES drafts(id),
  to_address TEXT NOT NULL,
  subject TEXT NOT NULL,
  body TEXT NOT NULL,
  sent_by TEXT NOT NULL,                -- human:<name> | auto
  sent_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS autonomy (
  category TEXT PRIMARY KEY,
  streak INTEGER NOT NULL DEFAULT 0,
  best_streak INTEGER NOT NULL DEFAULT 0,
  autonomous INTEGER NOT NULL DEFAULT 0,
  prompt_version TEXT,
  auto_sends INTEGER NOT NULL DEFAULT 0,
  granted_at TEXT,
  revoked_at TEXT,
  revoke_reason TEXT
);
CREATE TABLE IF NOT EXISTS style_rules (
  version INTEGER PRIMARY KEY,
  rules_json TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 0,
  based_on_reviews INTEGER NOT NULL,
  score_before REAL,
  score_after REAL,
  note TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL DEFAULT (datetime('now')),
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  email_id TEXT,
  detail TEXT
);
`;

export type Db = DatabaseSync;

export function openDb(path: string): Db {
  if (path !== ":memory:") mkdirSync(dirname(path), { recursive: true });
  const db = new DatabaseSync(path);
  db.exec("PRAGMA journal_mode = WAL; PRAGMA foreign_keys = ON; PRAGMA busy_timeout = 5000;");
  db.exec(SCHEMA);
  return db;
}

/** Run `fn` inside one transaction: everything is saved, or nothing is. */
export function tx<T>(db: Db, fn: () => T): T {
  db.exec("BEGIN IMMEDIATE");
  try {
    const result = fn();
    db.exec("COMMIT");
    return result;
  } catch (err) {
    db.exec("ROLLBACK");
    throw err;
  }
}

export function audit(db: Db, actor: string, action: string, emailId: string | null, detail: unknown = null): void {
  db.prepare("INSERT INTO audit (actor, action, email_id, detail) VALUES (?, ?, ?, ?)").run(
    actor,
    action,
    emailId,
    detail === null ? null : JSON.stringify(detail),
  );
}

/** node:sqlite returns loose row objects; these read one column with the right type. */
export const col = {
  str: (row: Record<string, unknown>, key: string): string => String(row[key] ?? ""),
  strOrNull: (row: Record<string, unknown>, key: string): string | null => (row[key] == null ? null : String(row[key])),
  num: (row: Record<string, unknown>, key: string): number => Number(row[key] ?? 0),
  bool: (row: Record<string, unknown>, key: string): boolean => Number(row[key] ?? 0) === 1,
};
