// Per-tab read/write lock. Reads share; act/nav/sensitive ops are exclusive and ordered (FIFO) so two clicks on one
// tab never interleave, while a page read does not wait for another read. A lock is released on timeout or Stop even
// if the handler is still running (it sees ctx.signal.aborted), so the queue can never wedge.

export class TabQueue {
  constructor() { this.locks = new Map(); }

  _lock(key) {
    let l = this.locks.get(key);
    if (!l) { l = { readers: 0, writer: false, waiters: [] }; this.locks.set(key, l); }
    return l;
  }

  /**
   * Wait for the lock. Resolves a release() function; rejects (without holding the lock) if `signal` aborts first.
   * @param {string|number} key
   * @param {"r"|"w"} mode
   * @param {AbortSignal} [signal]
   */
  acquire(key, mode, signal) {
    const l = this._lock(key);
    return new Promise((resolve, reject) => {
      const w = { mode, resolve: null };
      let done = false;
      const grant = () => {
        if (done) return;
        done = true;
        if (signal) signal.removeEventListener("abort", onAbort);
        if (mode === "w") l.writer = true; else l.readers++;
        let released = false;
        resolve(() => {
          if (released) return;
          released = true;
          if (mode === "w") l.writer = false; else l.readers--;
          this._pump(key, l);
        });
      };
      const onAbort = () => {
        if (done) return;
        done = true;
        const i = l.waiters.indexOf(w);
        if (i >= 0) l.waiters.splice(i, 1);
        this._pump(key, l);
        reject(signal.reason || new Error("aborted"));
      };
      w.resolve = grant;
      if (signal && signal.aborted) { done = true; reject(signal.reason || new Error("aborted")); return; }
      if (signal) signal.addEventListener("abort", onAbort, { once: true });
      l.waiters.push(w);
      this._pump(key, l);
    });
  }

  _pump(key, l) {
    // FIFO without starvation: the head waiter decides; consecutive readers are admitted together.
    while (l.waiters.length) {
      const head = l.waiters[0];
      if (head.mode === "w") {
        if (l.writer || l.readers) break;
        l.waiters.shift(); head.resolve();
        break;
      }
      if (l.writer) break;
      l.waiters.shift(); head.resolve();
    }
    if (!l.writer && !l.readers && !l.waiters.length) this.locks.delete(key);
  }

  /** Number of ops running or waiting on this key (for status). */
  depth(key) { const l = this.locks.get(key); return l ? l.readers + (l.writer ? 1 : 0) + l.waiters.length : 0; }
  get size() { return this.locks.size; }
}
