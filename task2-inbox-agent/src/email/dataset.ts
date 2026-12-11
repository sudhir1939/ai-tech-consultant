/** Load the labeled test emails (data/emails.jsonl), validating every line. */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { TASK_DIR } from "../config.ts";
import { type LabeledEmail, LabeledEmailSchema } from "./types.ts";

export const DATASET_PATH = resolve(TASK_DIR, "data", "emails.jsonl");

export function loadDataset(path = DATASET_PATH): LabeledEmail[] {
  return readFileSync(path, "utf8")
    .split(/\r?\n/)
    .filter((line) => line.trim().length > 0)
    .map((line, index) => {
      const parsed = LabeledEmailSchema.safeParse(JSON.parse(line));
      if (!parsed.success) throw new Error(`emails.jsonl line ${index + 1}: ${parsed.error.message}`);
      return parsed.data;
    });
}
