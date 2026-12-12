/**
 * Safety guard: plain rules (no AI) run on every draft before a human or the autosender sees it.
 * The model is told not to do these things; the guard checks that it really didn't.
 * Any issue forces human review and blocks autonomous sending.
 */

export interface GuardIssue {
  readonly code:
    | "price"
    | "refund_promise"
    | "compensation"
    | "deadline"
    | "guarantee"
    | "credentials"
    | "status_claim"
    | "unknown_link"
    | "empty";
  readonly message: string;
  readonly match: string;
}

const RULES: ReadonlyArray<{ code: GuardIssue["code"]; message: string; pattern: RegExp }> = [
  { code: "price", message: "States a price or amount of money", pattern: /[$£€₹]\s?\d|\b\d[\d,.]*\s?(?:usd|dollars|eur|euros|gbp|inr|rupees)\b/i },
  {
    code: "refund_promise",
    message: "Promises or confirms a refund",
    pattern: /\b(?:refund (?:has been|was|is|will be) (?:approved|issued|processed|sent)|we(?:'ll| will) (?:refund|issue a refund)|you(?:'ll| will) (?:receive|get) (?:a |your |the )?(?:full |partial )?refund|refund approved)\b/i,
  },
  { code: "compensation", message: "Offers compensation, credit or a discount", pattern: /\b(?:compensat\w*|account credit|credit (?:to|on) your account|free of charge|discount)\b/i },
  {
    code: "deadline",
    message: "Commits to a date or deadline",
    pattern: /\b(?:(?:by|before|within|until) (?:today|tonight|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|next week|the end of|end of|\d+\s*(?:hours?|days?|weeks?|business days?))|(?:will be|is) (?:fixed|resolved|ready|delivered) (?:today|tomorrow|by))\b/i,
  },
  { code: "guarantee", message: "Gives a guarantee", pattern: /\bguarantee(?:d|s)?\b/i },
  { code: "credentials", message: "Shares or asks for a password", pattern: /\b(?:your (?:new |temporary )?password is|password\s*:|send (?:us|me) your password)\b/i },
  {
    // The agent cannot see tickets, so "someone is already on it" is invented unless a human confirms it.
    code: "status_claim",
    message: "Claims work is already in progress",
    pattern: /\b(?:is|are|has been|have been|'s|'re) (?:currently |already |still |now |actively )+(?:looking|working|reviewing|investigating|checking|being|reviewed|handled)\b|\b(?:is|are) (?:looking into|working on|investigating|reviewing)\b/i,
  },
];

const URL_PATTERN = /https?:\/\/[^\s)<>"']+/gi;
const ALWAYS_ALLOWED_HOSTS = ["support.brilliantdirectories.com"];

export function checkDraft(reply: string, allowedUrls: readonly string[]): GuardIssue[] {
  const issues: GuardIssue[] = [];
  if (reply.trim().length === 0) {
    return [{ code: "empty", message: "The draft is empty", match: "" }];
  }
  for (const rule of RULES) {
    const found = reply.match(rule.pattern);
    if (found) issues.push({ code: rule.code, message: rule.message, match: found[0] });
  }
  const allowed = new Set(allowedUrls.map(normaliseUrl));
  for (const clean of findUrls(reply)) {
    if (!allowed.has(normaliseUrl(clean)) && !isAllowedHost(clean)) {
      issues.push({ code: "unknown_link", message: "Contains a link that did not come from the help center", match: clean });
    }
  }
  return issues;
}

/** Every link in a text, without the punctuation that ends the sentence. */
export function findUrls(text: string): string[] {
  return (text.match(URL_PATTERN) ?? []).map((url) => url.replace(/[.,;:!?\]]+$/, ""));
}

function normaliseUrl(url: string): string {
  return url.trim().replace(/\/$/, "").toLowerCase();
}

function isAllowedHost(url: string): boolean {
  try {
    return ALWAYS_ALLOWED_HOSTS.includes(new URL(url).hostname.toLowerCase());
  } catch {
    return false;
  }
}

/** Words that make any email high risk, whatever the model says (a safety net, not the classifier). */
const HIGH_RISK_WORDS = /\b(?:refund|money back|chargeback|charged twice|lawyer|legal action|sue|fraud|hacked|someone (?:else )?logged in|compensation|cancel)\w*\b/i;

export function hasHighRiskWords(text: string): boolean {
  return HIGH_RISK_WORDS.test(text);
}
