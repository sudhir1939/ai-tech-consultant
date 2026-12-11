/**
 * Command line:
 *   npm run cli -- draft E001        draft a reply for one test email (Knowledge Brain must be running)
 *   npm run cli -- dataset           show the test email counts per category and split
 */
import { loadSettings } from "./config.ts";
import { loadDataset } from "./email/dataset.ts";
import { InboxAgent, loadPrompts } from "./drafting/agent.ts";
import { KnowledgeClient } from "./knowledge-client/client.ts";
import { createLLM } from "./llm.ts";

async function main(): Promise<void> {
  const [command, arg] = process.argv.slice(2);
  const settings = loadSettings();

  if (command === "dataset") {
    const data = loadDataset();
    const counts = new Map<string, { dev: number; holdout: number }>();
    for (const item of data) {
      const c = counts.get(item.expected.category) ?? { dev: 0, holdout: 0 };
      c[item.split] += 1;
      counts.set(item.expected.category, c);
    }
    console.log(`${data.length} emails`);
    for (const [category, c] of counts) console.log(`  ${category.padEnd(20)} dev ${c.dev}  holdout ${c.holdout}`);
    return;
  }

  if (command === "draft" && arg) {
    const item = loadDataset().find((e) => e.email.id === arg);
    if (!item) throw new Error(`No email with id ${arg}`);
    const knowledge = new KnowledgeClient({
      baseUrl: settings.knowledgeUrl,
      apiKey: settings.knowledgeApiKey,
      timeoutMs: settings.knowledgeTimeoutMs,
    });
    const agent = new InboxAgent(createLLM(settings), knowledge, loadPrompts());
    const r = await agent.process(item.email);

    console.log(`Email ${r.emailId}: ${item.email.subject}`);
    console.log(`Category: ${r.classification.category} (expected ${item.expected.category}), risk ${r.classification.risk}`);
    console.log(`Summary: ${r.classification.summary}`);
    console.log(`Product question: ${r.classification.product_question ?? "-"}`);
    if (r.knowledge.kind === "result") {
      console.log(`Knowledge: ${r.knowledge.answer.status}; sources: ${r.knowledge.answer.sources.map((s) => s.title).join(" | ") || "-"}`);
    } else {
      console.log(`Knowledge: ${r.knowledge.kind}${r.knowledge.kind === "unavailable" ? ` (${r.knowledge.error})` : ""}`);
    }
    console.log(`Needs human: ${r.needsHuman}${r.reasons.length ? ` — ${r.reasons.join("; ")}` : ""}`);
    console.log(`\n--- draft (${r.model}, ${r.latencyMs} ms, ${r.inputTokens}/${r.outputTokens} tokens) ---\n`);
    console.log(r.draft?.reply ?? "(no draft)");
    if (r.draft?.commitments.length) console.log(`\nCommitments: ${r.draft.commitments.join("; ")}`);
    return;
  }

  console.log("Usage: npm run cli -- draft <EMAIL_ID> | dataset");
}

main().catch((err: unknown) => {
  console.error(err instanceof Error ? err.message : err);
  process.exitCode = 1;
});
