/** Comparing a draft with what the human actually sent. */

/**
 * "Unchanged" = same text after ignoring line endings, trailing spaces and blank-line runs.
 * Everything else counts as an edit, even one word or one comma: we are strict on purpose,
 * because autonomy should only be earned by drafts a human would send exactly as written.
 */
export function normalise(text: string): string {
  return text
    .replace(/\r\n?/g, "\n")
    .split("\n")
    .map((line) => line.replace(/[ \t]+/g, " ").trim())
    .join("\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

export function isUnchanged(draft: string, final: string): boolean {
  return normalise(draft) === normalise(final);
}

/**
 * Word-level similarity from 0 (nothing in common) to 1 (same words, same order):
 * 2 x longest-common-subsequence / (words in a + words in b). Used to measure how much a
 * reviewer changed a draft, and whether learned rules bring drafts closer to what humans send.
 */
export function similarity(a: string, b: string): number {
  const x = words(a);
  const y = words(b);
  if (x.length === 0 && y.length === 0) return 1;
  if (x.length === 0 || y.length === 0) return 0;
  let prev = new Array<number>(y.length + 1).fill(0);
  for (let i = 1; i <= x.length; i++) {
    const cur = new Array<number>(y.length + 1).fill(0);
    for (let j = 1; j <= y.length; j++) {
      cur[j] = x[i - 1] === y[j - 1] ? (prev[j - 1] ?? 0) + 1 : Math.max(prev[j] ?? 0, cur[j - 1] ?? 0);
    }
    prev = cur;
  }
  return (2 * (prev[y.length] ?? 0)) / (x.length + y.length);
}

function words(text: string): string[] {
  return text.toLowerCase().match(/[\p{L}\p{N}']+/gu) ?? [];
}
