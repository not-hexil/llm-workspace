/**
 * mapLimit(items, limit, fn, { signal } = {}) -> Promise<results[]>
 *  - items: any iterable. fn(item, index) may be sync or async; results keep input order.
 *  - At most `limit` calls run at once, and that many do run at once while items remain.
 *  - If fn throws or rejects, the returned promise rejects with that error straight away (without waiting
 *    for running calls) and no further calls start. No unhandled rejections, also when several calls fail.
 *  - signal (AbortSignal, optional): on abort, reject straight away with signal.reason and start nothing more;
 *    if already aborted, fn is never called. Its listener is removed once the promise settles.
 *  - limit that is not an integer >= 1: the promise rejects with a RangeError.
 */
export async function mapLimit(items, limit, fn, { signal } = {}) {
  throw new Error("not implemented");
}
