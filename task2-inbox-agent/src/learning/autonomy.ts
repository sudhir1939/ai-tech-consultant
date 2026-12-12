/**
 * The autonomy rule: "after 20 unchanged drafts of the same kind in a row, that kind may be sent
 * automatically." Our exact definitions (also in DESIGN.md):
 *
 * - Same kind      = same category (how_to, billing, ...).
 * - Unchanged      = the reviewer pressed Send without changing the text (see text.ts isUnchanged).
 * - In a row       = any edit, reject, "needs expert" or "no reply" resets the streak to 0.
 * - Same behaviour = the streak belongs to one prompt version. New prompt or new learned rules
 *                    means a new streak: 20 approvals of the OLD behaviour prove nothing about the new.
 * - Never          = categories with neverAutoSend (refunds, complaints, quotes, projects, security,
 *                    other) can build a streak (we show it) but are never made autonomous.
 * - Per email      = even in an autonomous category, an email still goes to a human if the agent
 *                    or guard flagged it (high risk, missing knowledge, price, promise...).
 * - Spot checks    = every Nth autonomous email still goes to a human. If the human changes it,
 *                    autonomy is revoked at once and the streak starts again from 0.
 * - Manual revoke  = a person can switch autonomy off any time (e.g. after a customer complaint).
 */
import { CATEGORIES, type Category, POLICY } from "../email/types.ts";
import { audit, col, type Db, tx } from "../store/db.ts";

export interface AutonomyState {
  readonly category: Category;
  readonly streak: number;
  readonly bestStreak: number;
  readonly autonomous: boolean;
  readonly neverAutoSend: boolean;
  readonly promptVersion: string | null;
  readonly autoSends: number;
  readonly grantedAt: string | null;
  readonly revokedAt: string | null;
  readonly revokeReason: string | null;
}

export type SendRoute = "review" | "auto_sent" | "spot_check";

export class Autonomy {
  constructor(
    private readonly db: Db,
    private readonly threshold: number,
    private readonly spotCheckEvery: number,
  ) {
    for (const category of CATEGORIES) {
      db.prepare("INSERT OR IGNORE INTO autonomy (category) VALUES (?)").run(category);
    }
  }

  get(category: Category): AutonomyState {
    const row = this.db.prepare("SELECT * FROM autonomy WHERE category = ?").get(category);
    if (!row) throw new Error(`unknown category ${category}`);
    return {
      category,
      streak: col.num(row, "streak"),
      bestStreak: col.num(row, "best_streak"),
      autonomous: col.bool(row, "autonomous"),
      neverAutoSend: POLICY[category].neverAutoSend,
      promptVersion: col.strOrNull(row, "prompt_version"),
      autoSends: col.num(row, "auto_sends"),
      grantedAt: col.strOrNull(row, "granted_at"),
      revokedAt: col.strOrNull(row, "revoked_at"),
      revokeReason: col.strOrNull(row, "revoke_reason"),
    };
  }

  all(): AutonomyState[] {
    return CATEGORIES.map((c) => this.get(c));
  }

  /**
   * Decide where a fresh draft goes. Pure decision + counter update for spot checks.
   * `needsHuman` is the agent's own per-email verdict (risk, guard, missing knowledge).
   */
  route(category: Category, needsHuman: boolean, promptVersion: string): SendRoute {
    const state = this.get(category);
    if (!state.autonomous || state.neverAutoSend || needsHuman) return "review";
    if (state.promptVersion !== promptVersion) return "review"; // behaviour changed since autonomy was earned
    const next = state.autoSends + 1;
    this.db.prepare("UPDATE autonomy SET auto_sends = ? WHERE category = ?").run(next, category);
    return next % this.spotCheckEvery === 0 ? "spot_check" : "auto_sent";
  }

  /** Record a human decision on a draft and update the streak. Returns the new state. */
  recordReview(category: Category, unchanged: boolean, promptVersion: string, wasSpotCheck: boolean, reviewer: string): AutonomyState {
    return tx(this.db, () => {
      const before = this.get(category);
      // A new prompt version starts a new streak.
      const base = before.promptVersion === promptVersion ? before.streak : 0;
      const streak = unchanged ? base + 1 : 0;
      const best = Math.max(before.bestStreak, streak);
      this.db
        .prepare("UPDATE autonomy SET streak = ?, best_streak = ?, prompt_version = ? WHERE category = ?")
        .run(streak, best, promptVersion, category);

      if (!unchanged && before.autonomous) {
        this.revokeInside(category, wasSpotCheck ? "spot check draft was changed by a reviewer" : "a reviewed draft was changed", reviewer);
      } else if (unchanged && !before.autonomous && !before.neverAutoSend && streak >= this.threshold) {
        this.db
          .prepare("UPDATE autonomy SET autonomous = 1, auto_sends = 0, granted_at = datetime('now'), revoke_reason = NULL WHERE category = ?")
          .run(category);
        audit(this.db, "system", "autonomy_granted", null, { category, streak, promptVersion });
      }
      return this.get(category);
    });
  }

  revoke(category: Category, reason: string, actor: string): void {
    tx(this.db, () => {
      this.db.prepare("UPDATE autonomy SET streak = 0 WHERE category = ?").run(category);
      this.revokeInside(category, reason, actor);
    });
  }

  private revokeInside(category: Category, reason: string, actor: string): void {
    this.db
      .prepare("UPDATE autonomy SET autonomous = 0, revoked_at = datetime('now'), revoke_reason = ? WHERE category = ?")
      .run(reason, category);
    audit(this.db, actor, "autonomy_revoked", null, { category, reason });
  }
}
