"""LRU cache whose entries also expire.

TTLCache(capacity, ttl, clock)
  - capacity < 1 or ttl <= 0 raises ValueError. `clock` is a function returning a monotonic number.
  - An entry is live while clock() < (time of its last put) + ttl. Expired entries behave as absent everywhere.
  - get(key, default=None): value of a live entry, else default. A hit makes the entry most recently used
    but does NOT extend its lifetime. Stored None values are real values.
  - put(key, value): insert or replace; replacing restarts the lifetime and makes it most recently used.
    When room is needed, expired entries go first; only then is the least recently used live entry evicted.
  - delete(key): True if a live entry was removed, else False.
  - len(cache): number of live entries.
  - All operations are amortised O(1): no scan over all entries.
"""


class TTLCache:
    def __init__(self, capacity, ttl, clock):
        raise NotImplementedError
