/** All settings in one place, read from the repo-root .env with safe defaults. */
import { config as loadEnv } from "dotenv";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

export const TASK_DIR = resolve(dirname(fileURLToPath(import.meta.url)), "..");
export const REPO_ROOT = resolve(TASK_DIR, "..");

loadEnv({ path: resolve(REPO_ROOT, ".env"), quiet: true });

const env = (name: string, fallback: string): string => (process.env[name] ?? fallback).trim();

export interface Settings {
  readonly knowledgeUrl: string;
  readonly knowledgeApiKey: string;
  readonly knowledgeTimeoutMs: number;
  readonly llmProvider: "gemini" | "anthropic";
  readonly geminiModel: string;
  readonly anthropicModel: string;
  readonly dbPath: string;
  readonly port: number;
  /** Consecutive unchanged drafts needed before a category may send on its own. */
  readonly autonomyThreshold: number;
  /** While autonomous, 1 in N sends is still shown to a human as a spot check. */
  readonly spotCheckEvery: number;
}

export function loadSettings(overrides: Partial<Settings> = {}): Settings {
  const provider = env("LLM_PROVIDER", "gemini");
  return {
    knowledgeUrl: env("KB_URL", "http://127.0.0.1:8001"),
    knowledgeApiKey: env("KB_API_KEY", ""),
    knowledgeTimeoutMs: Number(env("KB_TIMEOUT_MS", "60000")),
    llmProvider: provider === "anthropic" ? "anthropic" : "gemini",
    geminiModel: env("GEMINI_MODEL", "gemini-3.5-flash-lite"),
    anthropicModel: env("ANTHROPIC_MODEL", "claude-haiku-5-5"),
    dbPath: env("INBOX_DB", resolve(TASK_DIR, "data", "inbox.db")),
    port: Number(env("INBOX_PORT", "8002")),
    autonomyThreshold: Number(env("INBOX_AUTONOMY_THRESHOLD", "20")),
    spotCheckEvery: Number(env("INBOX_SPOT_CHECK_EVERY", "5")),
    ...overrides,
  };
}
