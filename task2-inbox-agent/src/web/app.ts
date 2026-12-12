/**
 * The review web app (Node's built-in http server, server-rendered pages, plain HTML forms).
 *
 * Pages:  /  inbox     /emails/:id  one email + draft + review buttons
 *         /autonomy    20-in-a-row counters, revoke     /learning  learned rules, learn, rollback
 *         /outbox      what was "sent" (simulated)      /audit     every action
 * JSON:   POST /api/emails  (receive + draft one email)   GET /api/emails/:id
 *
 * Every POST redirects back (so a browser refresh never repeats an action), and POSTs from
 * another website are refused (Origin check).
 */
import type { IncomingMessage, ServerResponse } from "node:http";

import { CATEGORIES, CategorySchema } from "../email/types.ts";
import { loadDataset } from "../email/dataset.ts";
import { MIN_CASES } from "../learning/style.ts";
import type { EmailStatus, InboxRow, InboxService, ReviewAction } from "../inbox/service.ts";
import { html, page, type Safe } from "./html.ts";

const MAX_BODY = 1_000_000;
const STATUSES: readonly EmailStatus[] = ["awaiting_review", "new", "sent", "needs_expert", "no_reply", "failed"];

interface Batch {
  running: boolean;
  done: number;
  total: number;
  errors: number;
  lastError: string | null;
}

export interface AppOptions {
  readonly threshold: number;
  readonly modelName: string;
}

export function createHandler(service: InboxService, options: AppOptions): (req: IncomingMessage, res: ServerResponse) => void {
  const batch: Batch = { running: false, done: 0, total: 0, errors: 0, lastError: null };
  let learning = false;

  async function draftAllNew(): Promise<void> {
    const todo = service.list("new");
    Object.assign(batch, { running: true, done: 0, total: todo.length, errors: 0, lastError: null });
    for (const row of todo) {
      try {
        await service.process(row.email.id);
      } catch (err) {
        batch.errors += 1;
        batch.lastError = err instanceof Error ? err.message : String(err);
      }
      batch.done += 1;
    }
    batch.running = false;
  }

  async function handle(req: IncomingMessage, res: ServerResponse): Promise<void> {
    const url = new URL(req.url ?? "/", "http://localhost");
    const path = url.pathname;
    const msg = url.searchParams.get("msg") ?? undefined;

    if (req.method === "POST" && !sameOrigin(req)) return send(res, 403, "text/plain", "Cross-site request refused");

    // ---------- JSON API ----------
    if (path === "/api/emails" && req.method === "POST") {
      const body = JSON.parse(await readBody(req)) as unknown;
      const { email } = service.receive(body);
      const draft = await service.process(email.id);
      return json(res, 200, summary(service.get(email.id), draft.id));
    }
    const apiMatch = path.match(/^\/api\/emails\/([^/]+)$/);
    if (apiMatch && req.method === "GET") {
      const row = service.get(decodeURIComponent(apiMatch[1] ?? ""));
      return row ? json(res, 200, summary(row, row.draft?.id ?? null)) : json(res, 404, { error: { code: "not_found", message: "No such email" } });
    }

    // ---------- pages ----------
    if (path === "/" && req.method === "GET") {
      const filter = url.searchParams.get("status");
      const status = STATUSES.find((s) => s === filter);
      return sendPage(res, page("Inbox", "/", inboxPage(service, status, batch, options), msg));
    }
    if (path === "/import" && req.method === "POST") {
      let added = 0;
      for (const item of loadDataset().filter((d) => d.split === "dev")) if (service.receive(item.email).isNew) added += 1;
      return redirect(res, "/", `Loaded ${added} new test emails (the 10 hold-out emails are kept for the final eval).`);
    }
    if (path === "/process-all" && req.method === "POST") {
      if (!batch.running) void draftAllNew();
      return redirect(res, "/", "Drafting all new emails in the background. Refresh to see progress.");
    }

    const emailMatch = path.match(/^\/emails\/([^/]+)(\/draft)?$/);
    if (emailMatch) {
      const id = decodeURIComponent(emailMatch[1] ?? "");
      const row = service.get(id);
      if (!row) return send(res, 404, "text/plain", "No such email");
      if (emailMatch[2] && req.method === "POST") {
        try {
          const draft = await service.process(id);
          return redirect(res, `/emails/${encodeURIComponent(id)}`, draft.route === "auto_sent" ? "Drafted and sent automatically (autonomous category)." : "Draft ready for review.");
        } catch (err) {
          return redirect(res, `/emails/${encodeURIComponent(id)}`, `Could not draft: ${err instanceof Error ? err.message : String(err)}`);
        }
      }
      return sendPage(res, page(row.email.subject, "/", emailPage(service, row, options), msg));
    }

    const reviewMatch = path.match(/^\/drafts\/(\d+)\/review$/);
    if (reviewMatch && req.method === "POST") {
      const form = new URLSearchParams(await readBody(req));
      const draft = service.getDraft(Number(reviewMatch[1]));
      if (!draft) return send(res, 404, "text/plain", "No such draft");
      const back = `/emails/${encodeURIComponent(draft.emailId)}`;
      const action = form.get("action");
      if (action !== "send" && action !== "reject" && action !== "needs_expert" && action !== "no_reply") return redirect(res, back, "Unknown action.");
      try {
        const reason = form.get("reason");
        const out = await service.review({
          draftId: draft.id,
          action: action satisfies ReviewAction,
          text: form.get("text") ?? "",
          ...(reason ? { reason } : {}),
          reviewer: (form.get("reviewer") ?? "").trim() || "reviewer",
        });
        const words: Record<typeof out.recorded, string> = {
          approve: "Sent unchanged",
          edit: "Sent with your edits",
          reject: out.sent ? "Draft rejected; your reply was sent" : "Draft rejected; the email will be drafted again",
          needs_expert: out.escalationId ? `Sent to an expert (Knowledge Brain escalation #${out.escalationId})` : "Marked as needing an expert (Knowledge Brain not reachable, escalation not created)",
          no_reply: "Marked as no reply needed",
        };
        const streak = out.autonomy.autonomous ? "autonomous" : `${out.autonomy.streak}/${options.threshold} in a row`;
        return redirect(res, back, out.duplicate ? "Already handled: nothing was sent twice." : `${words[out.recorded]}. ${out.autonomy.category}: ${streak}.`);
      } catch (err) {
        return redirect(res, back, `Not done: ${err instanceof Error ? err.message : String(err)}`);
      }
    }

    if (path === "/autonomy" && req.method === "GET") return sendPage(res, page("Autonomy", "/autonomy", autonomyPage(service, options), msg));
    const revokeMatch = path.match(/^\/autonomy\/([a-z_]+)\/revoke$/);
    if (revokeMatch && req.method === "POST") {
      const category = CategorySchema.parse(revokeMatch[1]);
      const form = new URLSearchParams(await readBody(req));
      service.autonomy.revoke(category, form.get("reason")?.trim() || "revoked by a person", "human:reviewer");
      return redirect(res, "/autonomy", `Autonomy for ${category} switched off; its count starts again from 0.`);
    }

    if (path === "/learning" && req.method === "GET") return sendPage(res, page("Learning", "/learning", learningPage(service, learning), msg));
    if (path === "/learning/run" && req.method === "POST") {
      if (learning) return redirect(res, "/learning", "Learning is already running.");
      learning = true;
      try {
        const out = await service.learner.learn("human:reviewer");
        const text =
          out.status === "not_enough_edits"
            ? `Need at least ${out.need} edited or rejected drafts to learn from (have ${out.have}).`
            : `Version ${out.version} ${out.status === "activated" ? "switched ON" : "NOT switched on"}: closeness to human replies ${out.before.similarity.toFixed(3)} → ${out.after.similarity.toFixed(3)} on ${out.testedOn} held-back edits.`;
        return redirect(res, "/learning", text);
      } catch (err) {
        return redirect(res, "/learning", `Learning failed: ${err instanceof Error ? err.message : String(err)}`);
      } finally {
        learning = false;
      }
    }
    const activateMatch = path.match(/^\/learning\/(\d+)\/activate$/);
    if (activateMatch && req.method === "POST") {
      service.learner.activate(Number(activateMatch[1]), "human:reviewer");
      return redirect(res, "/learning", `Rules version ${activateMatch[1]} is now active. Autonomy counts restart for the new behaviour.`);
    }

    if (path === "/outbox" && req.method === "GET") return sendPage(res, page("Outbox", "/outbox", outboxPage(service), msg));
    if (path === "/audit" && req.method === "GET") return sendPage(res, page("Audit log", "/audit", auditPage(service), msg));
    if (path === "/health") return json(res, 200, { status: "ok", model: options.modelName });

    return send(res, 404, "text/plain", "Not found");
  }

  return (req, res) => {
    handle(req, res).catch((err: unknown) => {
      const message = err instanceof Error ? err.message : String(err);
      if (!res.headersSent) {
        if ((req.url ?? "").startsWith("/api/")) json(res, 400, { error: { code: "bad_request", message } });
        else send(res, 500, "text/plain", `Error: ${message}`);
      }
    });
  };
}

// ---------------------------------------------------------------- pages

function statusTag(row: InboxRow): Safe {
  const route = row.draft?.route;
  if (row.status === "sent") return route === "auto_sent" ? html`<span class="tag ok">auto-sent</span>` : html`<span class="tag ok">sent</span>`;
  if (row.status === "awaiting_review") return route === "spot_check" ? html`<span class="tag warn">spot check</span>` : html`<span class="tag warn">needs review</span>`;
  if (row.status === "failed") return html`<span class="tag bad">failed</span>`;
  if (row.status === "needs_expert") return html`<span class="tag bad">with expert</span>`;
  return html`<span class="tag">${row.status.replace("_", " ")}</span>`;
}

function inboxPage(service: InboxService, status: EmailStatus | undefined, batch: Batch, options: AppOptions): Safe {
  const rows = service.list(status);
  const all = service.list();
  const count = (s: EmailStatus): number => all.filter((r) => r.status === s).length;
  return html`
<h1>Inbox</h1>
<div class="card row">
  <form method="post" action="/import"><button>Load test emails</button></form>
  <form method="post" action="/process-all"><button class="primary" ${batch.running ? "disabled" : ""}>Draft all new emails (${count("new")})</button></form>
  <span class="muted">${batch.running ? `Drafting ${batch.done}/${batch.total}…` : batch.total ? `Last batch: ${batch.done}/${batch.total} done, ${batch.errors} failed${batch.lastError ? ` (last error: ${batch.lastError.slice(0, 120)})` : ""}` : `Model: ${options.modelName}`}</span>
</div>
<p class="row"><a href="/">All (${all.length})</a>${STATUSES.map((s) => html` · <a href="/?status=${s}">${s.replace("_", " ")} (${count(s)})</a>`)}</p>
<table><thead><tr><th>Received</th><th>From</th><th>Subject</th><th>Kind</th><th>Status</th></tr></thead><tbody>
${rows.map(
  (r) => html`<tr><td class="muted">${r.email.receivedAt.slice(0, 16).replace("T", " ")}</td><td>${r.email.from.name}<br><span class="muted">${r.email.from.address}</span></td>
  <td><a href="/emails/${encodeURIComponent(r.email.id)}">${r.email.subject || "(no subject)"}</a></td>
  <td>${r.draft ? html`<span class="tag">${r.draft.category}</span> ${r.draft.result.classification.risk === "high" ? html`<span class="tag bad">high risk</span>` : ""}` : ""}</td><td>${statusTag(r)}</td></tr>`,
)}
${rows.length === 0 ? html`<tr><td colspan="5" class="muted">No emails here. Press “Load test emails”.</td></tr>` : ""}
</tbody></table>`;
}

function emailPage(service: InboxService, row: InboxRow, options: AppOptions): Safe {
  const { email, draft } = row;
  const sent = service.outbox.find(email.id);
  const r = draft?.result;
  const auto = draft ? service.autonomy.get(draft.category) : null;
  const canReview = draft && row.status === "awaiting_review";
  return html`
<p><a href="/">← Inbox</a></p>
<h1>${email.subject || "(no subject)"} ${statusTag(row)}</h1>
<div class="grid">
<section>
  <div class="card"><div class="muted">From ${email.from.name} &lt;${email.from.address}&gt; · ${email.receivedAt}</div><h2>Customer email</h2><pre>${email.body}</pre>
  ${email.thread.length ? html`<h2>Earlier in this thread</h2>${email.thread.map((m) => html`<div class="muted">${m.from} · ${m.sentAt}</div><pre>${m.body}</pre>`)}` : ""}</div>
  ${r ? html`<div class="card"><h2>What the agent understood</h2>
    <p><span class="tag">${r.classification.category}</span> <span class="tag ${r.classification.risk === "high" ? "bad" : r.classification.risk === "medium" ? "warn" : "ok"}">${r.classification.risk} risk</span></p>
    <p>${r.classification.summary}</p>
    <p class="muted">Question asked to the Knowledge Brain: ${r.classification.product_question ?? "none"}</p>
    ${r.knowledge.kind === "result"
      ? html`<p class="muted">Help center: <b>${r.knowledge.answer.status}</b></p><ul>${uniqueByUrl(r.knowledge.answer.sources).map((s) => html`<li><a href="${s.url}" target="_blank" rel="noreferrer">${s.title}</a> <span class="muted">${s.relevance.toFixed(2)}</span></li>`)}</ul>`
      : html`<p class="muted">Help center: ${r.knowledge.kind === "unavailable" ? `UNAVAILABLE (${r.knowledge.error})` : "not needed for this kind"}</p>`}
    ${r.reasons.length ? html`<p><b>Why a human must look:</b></p><ul class="reasons">${r.reasons.map((x) => html`<li>${x}</li>`)}</ul>` : html`<p class="muted">No warnings: this draft could be sent automatically once “${r.classification.category}” earns autonomy.</p>`}
    <p class="muted">${r.model} · ${r.promptVersion} · ${r.latencyMs} ms · ${r.inputTokens}+${r.outputTokens} tokens</p></div>` : ""}
</section>
<section>
  ${sent
    ? html`<div class="card"><h2>Sent ${sent.sentBy === "auto" ? "automatically" : `by ${sent.sentBy.replace("human:", "")}`}</h2><div class="muted">To ${sent.to} · ${sent.sentAt}</div><pre>${sent.body}</pre></div>`
    : ""}
  ${!draft || row.status === "new" || row.status === "failed"
    ? html`<div class="card"><h2>No draft yet</h2>${row.error ? html`<p class="tag bad">Last attempt failed: ${row.error}</p>` : ""}
       <form method="post" action="/emails/${encodeURIComponent(email.id)}/draft"><button class="primary">Draft a reply</button></form></div>`
    : ""}
  ${canReview && draft
    ? html`<div class="card"><h2>${draft.route === "spot_check" ? "Spot check: this would have been sent automatically" : "Review the draft"}</h2>
      ${draft.text ? "" : html`<p class="tag bad">No draft was written (see warnings). Write the reply yourself, or send to an expert.</p>`}
      <form method="post" action="/drafts/${draft.id}/review">
        <label class="muted" for="text">Reply (edit freely: any change counts as an edit)</label>
        <textarea id="text" name="text">${draft.text}</textarea>
        <p><label class="muted" for="reason">Reason for your change or decision (helps the agent learn)</label><input type="text" id="reason" name="reason" placeholder="e.g. too long; always ask for the site URL"></p>
        <p><label class="muted" for="reviewer">Your name</label><input type="text" id="reviewer" name="reviewer" value="reviewer"></p>
        <div class="row">
          <button class="primary" name="action" value="send">Send</button>
          <button name="action" value="reject" title="Draft was wrong. If you wrote your own reply above, it is sent.">Reject draft</button>
          <button name="action" value="needs_expert">Needs expert</button>
          <button name="action" value="no_reply" class="danger">No reply (spam / thanks)</button>
        </div>
        ${auto ? html`<p class="muted">${auto.category}: ${auto.neverAutoSend ? "never sent automatically" : auto.autonomous ? "autonomous" : `${auto.streak}/${options.threshold} unchanged in a row`}. Any change resets this count to 0.</p>` : ""}
      </form></div>`
    : ""}
</section></div>`;
}

function autonomyPage(service: InboxService, options: AppOptions): Safe {
  return html`<h1>Autonomy</h1>
<p class="muted">A kind of email may be sent without a human after ${options.threshold} drafts in a row are sent <b>unchanged</b>. Any edit, rejection or “needs expert” resets it to 0, and so does a new prompt or rules version. Every few autonomous emails are still shown to a human as a spot check; a changed spot check switches autonomy off.</p>
<table><thead><tr><th>Kind</th><th>Unchanged in a row</th><th>Status</th><th>Auto-sent</th><th>Last change</th><th></th></tr></thead><tbody>
${service.autonomy.all().map(
  (a) => html`<tr><td><b>${a.category}</b></td>
  <td><div class="bar" title="${a.streak}/${options.threshold}"><span style="width:${Math.min(100, (a.streak / options.threshold) * 100)}%"></span></div><span class="muted">${a.streak}/${options.threshold} (best ${a.bestStreak})</span></td>
  <td>${a.neverAutoSend ? html`<span class="tag">always human</span>` : a.autonomous ? html`<span class="tag ok">autonomous</span>` : html`<span class="tag warn">human review</span>`}</td>
  <td>${a.autoSends}</td>
  <td class="muted">${a.autonomous ? `granted ${a.grantedAt ?? ""}` : a.revokedAt ? `revoked ${a.revokedAt}: ${a.revokeReason ?? ""}` : ""}</td>
  <td>${a.autonomous ? html`<form method="post" action="/autonomy/${a.category}/revoke" class="row"><input type="text" name="reason" placeholder="reason" style="width:140px"><button class="danger">Switch off</button></form>` : ""}</td></tr>`,
)}
</tbody></table>
<p class="muted">Kinds: ${CATEGORIES.join(", ")}.</p>`;
}

function learningPage(service: InboxService, running: boolean): Safe {
  const active = service.learner.active();
  const cases = service.learner.cases().length;
  return html`<h1>Learning from edits</h1>
<div class="card"><h2>Active rules: version ${active.version}</h2>
${active.rules.length ? html`<ol>${active.rules.map((r) => html`<li>${r}</li>`)}</ol>` : html`<p class="muted">No learned rules yet: the agent uses only its base prompt.</p>`}
<form method="post" action="/learning/run" class="row"><button class="primary" ${running || cases < MIN_CASES ? "disabled" : ""}>Learn from ${cases} edited drafts</button>
<span class="muted">Needs at least ${MIN_CASES}. New rules are tested on the newest edits (kept aside) and switched on only if drafts get closer to what reviewers sent.</span></form></div>
<h2>All versions</h2>
<table><thead><tr><th>Version</th><th>Rules</th><th>Closeness before → after</th><th>Note</th><th></th></tr></thead><tbody>
${service.learner.versions().map(
  (v) => html`<tr><td>${v.version} ${v.active ? html`<span class="tag ok">active</span>` : ""}<br><span class="muted">${v.createdAt}</span></td>
  <td>${v.rules.length ? html`<ol>${v.rules.map((r) => html`<li>${r}</li>`)}</ol>` : html`<span class="muted">none</span>`}</td>
  <td>${v.scoreBefore === null ? "" : `${v.scoreBefore.toFixed(3)} → ${(v.scoreAfter ?? 0).toFixed(3)}`}</td><td class="muted">${v.note ?? ""}</td>
  <td>${v.active ? "" : html`<form method="post" action="/learning/${v.version}/activate"><button>Switch to this</button></form>`}</td></tr>`,
)}</tbody></table>`;
}

function outboxPage(service: InboxService): Safe {
  const sent = service.outbox.list();
  return html`<h1>Outbox <span class="muted">(simulated: nothing really leaves this computer)</span></h1>
<table><thead><tr><th>Sent</th><th>To</th><th>Subject</th><th>By</th><th>Message</th></tr></thead><tbody>
${sent.map((m) => html`<tr><td class="muted">${m.sentAt}</td><td>${m.to}</td><td><a href="/emails/${encodeURIComponent(m.emailId)}">${m.subject}</a></td><td>${m.sentBy === "auto" ? html`<span class="tag ok">auto</span>` : m.sentBy.replace("human:", "")}</td><td><details><summary>show</summary><pre>${m.body}</pre></details></td></tr>`)}
${sent.length === 0 ? html`<tr><td colspan="5" class="muted">Nothing sent yet.</td></tr>` : ""}</tbody></table>`;
}

function auditPage(service: InboxService): Safe {
  return html`<h1>Audit log <span class="muted">(newest first)</span></h1>
<table><thead><tr><th>When</th><th>Who</th><th>What</th><th>Email</th><th>Details</th></tr></thead><tbody>
${service.auditLog(300).map((a) => html`<tr><td class="muted">${a.at}</td><td>${a.actor}</td><td>${a.action}</td><td>${a.emailId ? html`<a href="/emails/${encodeURIComponent(a.emailId)}">${a.emailId}</a>` : ""}</td><td class="muted"><code>${(a.detail ?? "").slice(0, 300)}</code></td></tr>`)}
</tbody></table>`;
}

// ---------------------------------------------------------------- plumbing

function summary(row: InboxRow | null, draftId: number | null): unknown {
  if (!row) return null;
  const d = row.draft;
  return {
    email_id: row.email.id,
    status: row.status,
    draft_id: draftId,
    route: d?.route ?? null,
    category: d?.category ?? null,
    risk: d?.result.classification.risk ?? null,
    needs_human: d?.result.needsHuman ?? null,
    reasons: d?.result.reasons ?? [],
    draft: d?.text ?? null,
    knowledge_status: d?.result.knowledge.kind === "result" ? d.result.knowledge.answer.status : d?.result.knowledge.kind ?? null,
  };
}

function sameOrigin(req: IncomingMessage): boolean {
  const origin = req.headers.origin;
  if (!origin) return true; // curl / scripts / same-origin form posts in some browsers
  try {
    return new URL(origin).host === req.headers.host;
  } catch {
    return false;
  }
}

async function readBody(req: IncomingMessage): Promise<string> {
  let size = 0;
  const chunks: Buffer[] = [];
  for await (const chunk of req) {
    const buf = chunk as Buffer;
    size += buf.length;
    if (size > MAX_BODY) throw new Error("Request too large");
    chunks.push(buf);
  }
  return Buffer.concat(chunks).toString("utf8");
}

function send(res: ServerResponse, status: number, type: string, body: string): void {
  res.writeHead(status, { "Content-Type": `${type}; charset=utf-8`, "X-Content-Type-Options": "nosniff" });
  res.end(body);
}

function sendPage(res: ServerResponse, body: string): void {
  res.writeHead(200, {
    "Content-Type": "text/html; charset=utf-8",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
  });
  res.end(body);
}

function json(res: ServerResponse, status: number, data: unknown): void {
  send(res, status, "application/json", JSON.stringify(data));
}

function redirect(res: ServerResponse, to: string, msg: string): void {
  res.writeHead(303, { Location: `${to}?msg=${encodeURIComponent(msg)}` });
  res.end();
}


/** Several passages can come from one article; show each article once (best passage first). */
function uniqueByUrl<T extends { url: string }>(items: readonly T[]): T[] {
  const seen = new Set<string>();
  return items.filter((item) => (seen.has(item.url) ? false : (seen.add(item.url), true)));
}
