def active_stats(intervals, queries):
    """For every query time t: (count, total weight, id of the heaviest interval or None) over the intervals
    active at t. An interval (id, start, end, weight) is active when start <= t < end. Ties on weight go to the
    interval that comes first in `intervals`. Results are in query order; queries are in any order."""
    out = []
    for t in queries:
        active = [iv for iv in intervals if iv[1] <= t < iv[2]]
        best = None
        for iv in active:
            if best is None or iv[3] > best[3]:
                best = iv
        out.append((len(active), sum(iv[3] for iv in active), best[0] if best else None))
    return out
