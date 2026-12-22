export async function mapLimit(items, limit, fn, { signal } = {}) {
  if (!Number.isInteger(limit) || limit < 1) throw new RangeError("limit");
  signal?.throwIfAborted();
  return new Promise((resolve, reject) => {
    const it = items[Symbol.iterator](), out = [];
    let i = 0, active = 0, done = false, over = false;
    const onAbort = () => finish(reject, signal.reason);
    const finish = (f, v) => { if (over) return; over = true; signal?.removeEventListener("abort", onAbort); f(v); };
    signal?.addEventListener("abort", onAbort);
    const pump = () => {
      while (!over && !done && active < limit) {
        let n;
        try { n = it.next(); } catch (e) { return finish(reject, e); }
        if (n.done) { done = true; break; }
        const k = i++; active++;
        let r;
        try { r = Promise.resolve(fn(n.value, k)); } catch (e) { return finish(reject, e); }
        r.then((v) => { out[k] = v; active--; pump(); }, (e) => finish(reject, e));
      }
      if (done && active === 0) finish(resolve, out);
    };
    pump();
  });
}
