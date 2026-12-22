from collections import OrderedDict
class TTLCache:
    def __init__(self, capacity, ttl, clock):
        if capacity < 1 or ttl <= 0: raise ValueError
        self.c, self.ttl, self.clock = capacity, ttl, clock
        self.lru, self.age = OrderedDict(), OrderedDict()
    def _purge(self):
        now = self.clock()
        while self.age:
            k, t = next(iter(self.age.items()))
            if now < t + self.ttl: break
            del self.age[k], self.lru[k]
    def get(self, key, default=None):
        self._purge()
        if key not in self.lru: return default
        self.lru.move_to_end(key); return self.lru[key]
    def put(self, key, value):
        self._purge()
        if key not in self.lru and len(self.lru) >= self.c:
            k, _ = self.lru.popitem(last=False); del self.age[k]
        self.lru[key] = value; self.lru.move_to_end(key)
        self.age[key] = self.clock(); self.age.move_to_end(key)
    def delete(self, key):
        self._purge()
        if key not in self.lru: return False
        del self.lru[key], self.age[key]; return True
    def __len__(self): self._purge(); return len(self.lru)
