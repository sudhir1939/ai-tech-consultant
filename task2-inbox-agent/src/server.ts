/** Start the review web app:  npm start   then open http://127.0.0.1:8002 */
import { createServer } from "node:http";

import { loadSettings } from "./config.ts";
import { buildService } from "./setup.ts";
import { createHandler } from "./web/app.ts";

const settings = loadSettings();
const service = buildService(settings);
const model = settings.llmProvider === "anthropic" ? settings.anthropicModel : settings.geminiModel;

// 127.0.0.1 only: the review app is not reachable from other computers.
createServer(createHandler(service, { threshold: settings.autonomyThreshold, modelName: model })).listen(settings.port, "127.0.0.1", () => {
  console.log(`Inbox Agent: http://127.0.0.1:${settings.port}  (Knowledge Brain: ${settings.knowledgeUrl}, model: ${model})`);
});
