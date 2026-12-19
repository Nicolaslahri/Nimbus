// Exponential backoff with jitter. rand() must return [0,1).

import { T } from "./config.js";

/** Delay before retry number `attempt` (0 = first retry): base*2^n capped, then jittered into [50%,100%]. */
export function backoffDelay(attempt, rand = Math.random, base = T.backoffBaseMs, cap = T.backoffCapMs) {
  const n = Math.max(0, Math.min(attempt | 0, 30));
  const raw = Math.min(cap, base * 2 ** n);
  return Math.round(raw * (0.5 + 0.5 * rand()));
}
