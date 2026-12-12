/** Build the InboxService from settings (shared by the web server and the command line). */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { loadSettings, TASK_DIR } from "./config.ts";
import { InboxService } from "./inbox/service.ts";
import { KnowledgeClient } from "./knowledge-client/client.ts";
import { createLLM } from "./llm.ts";
import { openDb } from "./store/db.ts";

export function buildService(settings = loadSettings()): InboxService {
  return new InboxService({
    db: openDb(settings.dbPath),
    llm: createLLM(settings),
    knowledge: new KnowledgeClient({ baseUrl: settings.knowledgeUrl, apiKey: settings.knowledgeApiKey, timeoutMs: settings.knowledgeTimeoutMs }),
    autonomyThreshold: settings.autonomyThreshold,
    spotCheckEvery: settings.spotCheckEvery,
    learnPrompt: readFileSync(resolve(TASK_DIR, "prompts", "learn_v1.md"), "utf8"),
  });
}
