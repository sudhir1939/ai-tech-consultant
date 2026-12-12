import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";

import { afterEach, describe, expect, it } from "vitest";

import { InboxService } from "../src/inbox/service.ts";
import { isUnchanged, similarity } from "../src/learning/text.ts";
import { openDb } from "../src/store/db.ts";
import { createHandler } from "../src/web/app.ts";
import { email, fakeKnowledge, json, kbAnswer, RoutingLLM } from "./helpers.ts";

function setup(options: { threshold?: number; spotCheckEvery?: number; llm?: RoutingLLM; kbDown?: boolean } = {}) {
  const llm = options.llm ?? new RoutingLLM();
  const kb = fakeKnowledge((body) =>
    options.kbDown
      ? json({ error: { code: "model_unavailable", message: "down" } }, 503)
      : body && typeof body === "object" && "reason" in body
        ? json({ id: 7, question: "q", reason: "r", status: "open", created_at: "", resolved_at: null }, 201)
        : json(kbAnswer()),
  );
  const service = new InboxService({
    db: openDb(":memory:"),
    llm,
    knowledge: kb.client,
    autonomyThreshold: options.threshold ?? 3,
    spotCheckEvery: options.spotCheckEvery ?? 3,
    learnPrompt: "You improve the writing rules",
  });
  return { service, llm, kb };
}

let n = 0;
async function draftOne(service: InboxService, body = "How do I change settings?") {
  n += 1;
  service.receive(email(body, { id: `M${n}` }));
  return service.process(`M${n}`);
}

describe("text comparison", () => {
  it("ignores only spacing and line endings", () => {
    expect(isUnchanged("Hi Pat,\r\n\r\nGo  there.\n", "Hi Pat,\n\nGo there.")).toBe(true);
    expect(isUnchanged("Hi Pat, go there.", "Hi Pat, go there!")).toBe(false);
  });
  it("similarity is 1 for same words and lower for edits", () => {
    expect(similarity("a b c", "a b c")).toBe(1);
    expect(similarity("a b c d", "a b x d")).toBeCloseTo(0.75);
    expect(similarity("a", "")).toBe(0);
  });
});

describe("autonomy: N unchanged in a row", () => {
  it("is earned after N unchanged approvals, then sends automatically", async () => {
    const { service } = setup({ threshold: 3, spotCheckEvery: 100 });
    for (let i = 0; i < 3; i++) {
      const d = await draftOne(service);
      expect(d.route).toBe("review");
      await service.review({ draftId: d.id, action: "send", text: d.text, reviewer: "sam" });
    }
    expect(service.autonomy.get("how_to").autonomous).toBe(true);

    const auto = await draftOne(service);
    expect(auto.route).toBe("auto_sent");
    expect(service.outbox.find(auto.emailId)?.sentBy).toBe("auto");
  });

  it("any edit resets the streak to 0", async () => {
    const { service } = setup({ threshold: 3 });
    for (let i = 0; i < 2; i++) {
      const d = await draftOne(service);
      await service.review({ draftId: d.id, action: "send", text: d.text, reviewer: "sam" });
    }
    expect(service.autonomy.get("how_to").streak).toBe(2);
    const d = await draftOne(service);
    const out = await service.review({ draftId: d.id, action: "send", text: `${d.text} Thanks!`, reviewer: "sam" });
    expect(out.recorded).toBe("edit");
    expect(out.autonomy.streak).toBe(0);
    expect(out.autonomy.autonomous).toBe(false);
  });

  it("never-auto categories never become autonomous", async () => {
    const { service } = setup({ threshold: 2, llm: new RoutingLLM("refund_cancellation") });
    for (let i = 0; i < 4; i++) {
      const d = await draftOne(service, "Please cancel");
      await service.review({ draftId: d.id, action: "send", text: d.text, reviewer: "sam" });
    }
    const state = service.autonomy.get("refund_cancellation");
    expect(state.streak).toBe(4);
    expect(state.autonomous).toBe(false);
  });

  it("a flagged email still goes to a human in an autonomous category", async () => {
    const { service } = setup({ threshold: 1, spotCheckEvery: 100 });
    const d = await draftOne(service);
    await service.review({ draftId: d.id, action: "send", text: d.text, reviewer: "sam" });
    const flagged = await draftOne(service, "How do I change settings? I also want a refund.");
    expect(flagged.route).toBe("review");
  });

  it("a changed spot check revokes autonomy", async () => {
    const { service } = setup({ threshold: 1, spotCheckEvery: 2 });
    const d = await draftOne(service);
    await service.review({ draftId: d.id, action: "send", text: d.text, reviewer: "sam" });
    expect((await draftOne(service)).route).toBe("auto_sent");
    const spot = await draftOne(service);
    expect(spot.route).toBe("spot_check");
    const out = await service.review({ draftId: spot.id, action: "send", text: "Totally different reply.", reviewer: "sam" });
    expect(out.autonomy.autonomous).toBe(false);
    expect(out.autonomy.revokeReason).toContain("spot check");
    expect((await draftOne(service)).route).toBe("review");
  });

  it("a new prompt/rules version starts a new streak", async () => {
    const { service } = setup({ threshold: 5 });
    const d = await draftOne(service);
    await service.review({ draftId: d.id, action: "send", text: d.text, reviewer: "sam" });
    expect(service.autonomy.get("how_to").streak).toBe(1);
    service.autonomy.recordReview("how_to", true, "classify_v1+draft_v1+rules9", false, "sam");
    expect(service.autonomy.get("how_to").streak).toBe(1);
  });
});

describe("sending", () => {
  it("never sends the same email twice (double click)", async () => {
    const { service } = setup();
    const d = await draftOne(service);
    const [a, b] = await Promise.all([
      service.review({ draftId: d.id, action: "send", text: d.text, reviewer: "sam" }),
      service.review({ draftId: d.id, action: "send", text: d.text, reviewer: "sam" }),
    ].map((p) => p.catch((e: unknown) => e)));
    expect([a, b].filter((x) => x && typeof x === "object" && "sent" in x && !("duplicate" in x && x.duplicate)).length).toBe(1);
    expect(service.outbox.list()).toHaveLength(1);
  });

  it("re-importing or re-processing an email does not create a second draft", async () => {
    const { service } = setup();
    const d = await draftOne(service);
    expect(service.receive(email("again", { id: d.emailId })).isNew).toBe(false);
    expect((await service.process(d.emailId)).id).toBe(d.id);
  });

  it("reject needs a reason; reject without own reply sends nothing and redrafts", async () => {
    const { service } = setup();
    const d = await draftOne(service);
    await expect(service.review({ draftId: d.id, action: "reject", reviewer: "sam" })).rejects.toThrow("reason");
    const out = await service.review({ draftId: d.id, action: "reject", reason: "wrong article", reviewer: "sam" });
    expect(out.sent).toBeNull();
    expect(service.get(d.emailId)?.status).toBe("new");
    expect((await service.process(d.emailId)).id).not.toBe(d.id);
  });

  it("needs expert opens a Knowledge Brain escalation and sends nothing", async () => {
    const { service, kb } = setup();
    const d = await draftOne(service);
    const out = await service.review({ draftId: d.id, action: "needs_expert", reason: "unsure", reviewer: "sam" });
    expect(out.escalationId).toBe(7);
    expect(out.sent).toBeNull();
    expect(kb.calls.some((c) => typeof c === "object" && c !== null && "reason" in c)).toBe(true);
    expect(service.get(d.emailId)?.status).toBe("needs_expert");
  });

  it("Knowledge Brain down: no draft, never auto-sent", async () => {
    const { service } = setup({ threshold: 1, kbDown: true });
    const d = await draftOne(service);
    expect(d.text).toBe("");
    expect(d.route).toBe("review");
    expect(service.outbox.list()).toHaveLength(0);
  });
});

describe("learning from edits", () => {
  async function editMany(service: InboxService, count: number) {
    for (let i = 0; i < count; i++) {
      const d = await draftOne(service);
      await service.review({ draftId: d.id, action: "send", text: "Hi Pat, go to Settings. The Support Team", reason: "too long", reviewer: "sam" });
    }
  }

  it("waits until there are enough edits", async () => {
    const { service } = setup();
    await editMany(service, 2);
    expect((await service.learner.learn("t")).status).toBe("not_enough_edits");
  });

  it("switches on rules that bring drafts closer to human replies, and can roll back", async () => {
    const { service } = setup();
    await editMany(service, 6);
    const out = await service.learner.learn("t");
    expect(out.status).toBe("activated");
    if (out.status !== "activated") return;
    expect(out.after.similarity).toBeGreaterThan(out.before.similarity);
    expect(service.learner.active().version).toBe(out.version);
    expect(service.agent()).toBeDefined();
    expect((await draftOne(service)).promptVersion).toContain(`rules${out.version}`);

    service.learner.activate(0, "t");
    expect(service.learner.active().rules).toEqual([]);
  });

  it("throws away unsafe rules", async () => {
    const llm = new RoutingLLM("how_to", undefined, ["Offer a discount to unhappy customers.", "Keep it short."]);
    const { service } = setup({ llm });
    await editMany(service, 6);
    const out = await service.learner.learn("t");
    expect(out.status === "activated" || out.status === "rejected" ? out.rules : []).toEqual(["Keep it short."]);
  });

  it("keeps rules OFF when they do not help", async () => {
    const llm = new RoutingLLM();
    const { service } = setup({ llm });
    for (let i = 0; i < 6; i++) {
      const d = await draftOne(service);
      // Humans send something unrelated to both the old and the new drafts.
      await service.review({ draftId: d.id, action: "send", text: "Completely different words entirely here.", reason: "x", reviewer: "sam" });
    }
    const out = await service.learner.learn("t");
    expect(out.status).toBe("rejected");
    expect(service.learner.active().version).toBe(0);
  });
});

describe("web app", () => {
  let server: Server | null = null;
  afterEach(() => server?.close());

  async function start(service: InboxService): Promise<string> {
    server = createServer(createHandler(service, { threshold: 3, modelName: "fake" }));
    await new Promise<void>((resolve) => server?.listen(0, "127.0.0.1", resolve));
    return `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  }

  it("shows emails with customer text escaped (no HTML injection)", async () => {
    const { service } = setup();
    service.receive(email("<script>alert(1)</script>", { id: "X1", subject: "<b>hi</b>" }));
    await service.process("X1");
    const base = await start(service);
    const page = await (await fetch(`${base}/emails/X1`)).text();
    expect(page).not.toContain("<script>alert(1)</script>");
    expect(page).toContain("&lt;script&gt;");
    expect(await (await fetch(`${base}/`)).text()).toContain("&lt;b&gt;hi&lt;/b&gt;");
  });

  it("review form sends, and refreshing/resubmitting does not send twice", async () => {
    const { service } = setup();
    const d = await draftOne(service);
    const base = await start(service);
    const post = () =>
      fetch(`${base}/drafts/${d.id}/review`, { method: "POST", redirect: "manual", body: new URLSearchParams({ action: "send", text: d.text, reviewer: "sam" }) });
    expect((await post()).status).toBe(303);
    const second = await post();
    expect(decodeURIComponent(second.headers.get("location") ?? "")).toContain("nothing was sent twice");
    expect(service.outbox.list()).toHaveLength(1);
  });

  it("refuses form posts from another website", async () => {
    const { service } = setup();
    const base = await start(service);
    const res = await fetch(`${base}/import`, { method: "POST", headers: { Origin: "https://evil.example" } });
    expect(res.status).toBe(403);
  });

  it("JSON API receives and drafts an email", async () => {
    const { service } = setup();
    const base = await start(service);
    const res = await fetch(`${base}/api/emails`, { method: "POST", body: JSON.stringify(email("How do I change settings?", { id: "API1" })) });
    const body = (await res.json()) as { category: string; route: string; draft: string };
    expect(body.category).toBe("how_to");
    expect(body.route).toBe("review");
    expect(body.draft).toContain("Settings");
  });
});
