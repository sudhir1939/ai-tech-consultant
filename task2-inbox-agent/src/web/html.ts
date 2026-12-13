/** Tiny HTML helpers. Every value goes through esc(): customer emails are untrusted text. */

export function esc(value: unknown): string {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/** Marks a string as already-safe HTML so html`` does not escape it again. */
export class Safe {
  constructor(readonly value: string) {}
  toString(): string {
    return this.value;
  }
}

/** Template tag: html`<p>${userText}</p>` escapes userText automatically. */
export function html(strings: TemplateStringsArray, ...values: unknown[]): Safe {
  let out = strings[0] ?? "";
  values.forEach((value, i) => {
    out += render(value) + (strings[i + 1] ?? "");
  });
  return new Safe(out);
}

function render(value: unknown): string {
  if (value instanceof Safe) return value.value;
  if (Array.isArray(value)) return value.map(render).join("");
  if (value === null || value === undefined || value === false) return "";
  return esc(value);
}

const NAV: ReadonlyArray<[string, string]> = [
  ["/", "Inbox"],
  ["/autonomy", "Automatic sending"],
  ["/learning", "What it learned"],
  ["/outbox", "Sent"],
  ["/audit", "History"],
];

export function page(title: string, active: string, body: Safe, flash?: string, refreshTo?: string): string {
  return html`<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
${refreshTo ? html`<meta http-equiv="refresh" content="4;url=${refreshTo}">` : ""}
<title>${title} · Inbox Agent</title>
<style>
  :root { --ink:#1d2330; --muted:#5d6675; --line:#dfe3ea; --bg:#f6f7f9; --card:#fff; --accent:#2457c5;
          --ok:#1f7a45; --warn:#9a6200; --bad:#b3261e; }
  * { box-sizing:border-box } body { margin:0; font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif; color:var(--ink); background:var(--bg) }
  header { background:var(--card); border-bottom:1px solid var(--line); padding:0 24px; display:flex; gap:24px; align-items:center }
  header strong { padding:14px 0 } nav a { display:inline-block; padding:14px 10px; color:var(--muted); text-decoration:none; border-bottom:2px solid transparent }
  nav a.on { color:var(--ink); border-color:var(--accent) } main { max-width:1100px; margin:0 auto; padding:24px }
  h1 { font-size:22px; margin:0 0 16px } h2 { font-size:17px; margin:24px 0 8px }
  .card { background:var(--card); border:1px solid var(--line); border-radius:8px; padding:16px; margin-bottom:16px }
  table { width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); border-radius:8px; overflow:hidden }
  th,td { text-align:left; padding:8px 10px; border-bottom:1px solid var(--line); vertical-align:top } th { font-size:13px; color:var(--muted); font-weight:600 }
  a { color:var(--accent) } .muted { color:var(--muted); font-size:13px }
  .tag { display:inline-block; padding:1px 8px; border-radius:10px; font-size:12px; background:#eef1f6; color:var(--muted); white-space:nowrap }
  .tag.ok { background:#e3f4ea; color:var(--ok) } .tag.warn { background:#fdf1dc; color:var(--warn) } .tag.bad { background:#fbe5e3; color:var(--bad) }
  pre, textarea { font:14px/1.5 ui-monospace,Consolas,monospace; white-space:pre-wrap; word-break:break-word }
  pre { margin:0; background:#fafbfc; border:1px solid var(--line); border-radius:6px; padding:12px }
  textarea { width:100%; min-height:280px; padding:12px; border:1px solid var(--line); border-radius:6px }
  input[type=text] { width:100%; padding:8px; border:1px solid var(--line); border-radius:6px; font:inherit }
  button { font:inherit; padding:8px 14px; border-radius:6px; border:1px solid var(--line); background:var(--card); cursor:pointer }
  button.primary { background:var(--accent); color:#fff; border-color:var(--accent) } button.danger { color:var(--bad) }
  .row { display:flex; gap:8px; flex-wrap:wrap; align-items:center } .grid { display:grid; grid-template-columns:1fr 1fr; gap:16px }
  .flash { background:#e8effc; border:1px solid #c6d6f5; padding:10px 14px; border-radius:6px; margin-bottom:16px }
  ul.reasons { margin:4px 0 0; padding-left:18px } .bar { height:8px; background:#eef1f6; border-radius:4px; overflow:hidden; min-width:120px }
  .bar span { display:block; height:100% ; background:var(--accent) }
  .suite { background:var(--ink); color:#c3cad6; font-size:14px; padding:8px 24px; display:flex; gap:18px; flex-wrap:wrap }
  .suite a { color:#c3cad6; text-decoration:none } .suite a:hover, .suite b { color:#fff }
  summary { cursor:pointer; color:var(--accent) } details.card > summary { font-weight:600 }
  .steps { display:grid; grid-template-columns:repeat(auto-fit,minmax(210px,1fr)); gap:16px; margin-top:12px } .steps b { display:block }
  a.button { padding:8px 14px; border-radius:6px; background:var(--accent); color:#fff; text-decoration:none }
  .pill { padding:5px 12px; border:1px solid var(--line); border-radius:99px; background:var(--card); text-decoration:none; font-size:14px }
  .pill:hover { border-color:var(--accent) } .pill.on { background:var(--accent); border-color:var(--accent); color:#fff }
  label { display:block; font-weight:600; margin:12px 0 4px } dt { font-weight:600; margin-top:8px } dd { margin:0; color:var(--muted) }
  textarea.short { min-height:140px } .todo { border-left:4px solid var(--accent) } .scroll { overflow-x:auto }
  a:focus-visible, button:focus-visible, summary:focus-visible, textarea:focus-visible, input:focus-visible { outline:3px solid #9db6f5; outline-offset:2px }
  @media (max-width:800px) { .grid { grid-template-columns:1fr } }
</style></head>
<body><div class="suite"><a href="http://localhost:8001">1. Knowledge Brain</a><b>2. Inbox Agent</b><a href="http://localhost:8003">3. Meeting to Scope</a></div>
<header><strong>Inbox Agent</strong><nav>${NAV.map(([href, label]) => html`<a href="${href}" class="${href === active ? "on" : ""}">${label}</a>`)}</nav></header>
<main>${flash ? html`<div class="flash" role="status">${flash}</div>` : ""}${body}</main></body></html>`.value;
}
