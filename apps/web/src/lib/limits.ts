// Turns a refusal from the server into what the page should say about the
// account's limits. Stacks credits and cloud storage cost the project money,
// so the server meters them (docs/plan-dual-edition.md, "Cost-based tiers"):
//
//   402 + "confirm your email"      the account isn't verified yet
//   402 + "paused for everyone"     the global circuit breaker tripped
//   402 (anything else)             this week's credits are used up
//   413                             a course or the account is out of storage
//   429                             too many requests; wait a moment
//   503 + "no model provider"     this server has no Stacks credits set up
//
// Own keys and local work are never limited, so every message says what
// still works.

export type LimitKind = 'unverified' | 'over_budget' | 'paused' | 'over_storage' | 'rate_limited' | 'no_model';

export interface Limit {
  kind: LimitKind;
  title: string;
  message: string;
  /** Where the user can act on it. */
  action: { label: string; href: string } | null;
}

export interface Refusal {
  status: number;
  message: string;
}

const ACCOUNT = { label: 'Plan and usage', href: '/account' };

export function describeLimit(error: Refusal): Limit | null {
  const text = error.message.toLowerCase();
  if (error.status === 402) {
    if (text.includes('confirm your email')) {
      return {
        kind: 'unverified',
        title: 'Confirm your email first',
        message: 'Stacks credits start once your email is confirmed. Check your inbox for the link, or add your own key.',
        action: ACCOUNT
      };
    }
    if (text.includes('paused for everyone')) {
      return {
        kind: 'paused',
        title: 'Stacks credits are paused',
        message: 'Credits are paused for everyone for now. Your own key still works.',
        action: ACCOUNT
      };
    }
    return {
      kind: 'over_budget',
      title: "This week's credits are used up",
      message: 'They renew on Monday. Your own key still works in the meantime.',
      action: ACCOUNT
    };
  }
  if (error.status === 413) {
    return {
      kind: 'over_storage',
      title: 'Out of cloud storage',
      message: error.message || 'This upload would go past your plan’s cloud storage. Remove a file to make room.',
      action: ACCOUNT
    };
  }
  if (error.status === 429) {
    return {
      kind: 'rate_limited',
      title: 'Slow down a moment',
      message: error.message || 'Too many requests in a short time. Try again in a minute.',
      action: null
    };
  }
  if (error.status === 503 && text.includes('no model provider')) {
    return {
      kind: 'no_model',
      title: 'No model is available',
      message: 'Stacks credits aren’t set up on this server yet. Add your own key to ask questions.',
      action: { label: 'Add your own key', href: '/account' }
    };
  }
  return null;
}

/** A meter's share used, 0..1, for the usage bars. */
export function share(spent: number, budget: number): number {
  if (budget <= 0) return 1;
  return Math.min(1, Math.max(0, spent / budget));
}
