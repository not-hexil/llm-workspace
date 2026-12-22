# Task co-k01-buddy

## Prompt

Implement the buddy allocator in buddy.c (C17). The contract is in buddy.h, which is fixed.
./run.sh builds tests/*.c with ASan+UBSan.

Files given to the model (read them under bench/): fixtures/coder/buddy/buddy.h, fixtures/coder/buddy/buddy.c, fixtures/coder/buddy/tests/basic.c

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Buddy computed by XOR of the block index/offset with the block size
2. Block size recoverable from the pointer alone (per-block order map or header outside the arena)
3. Merge loop stops at the top order and only merges a buddy that is free at the same order

## Answers

### Answer A

Automated tests: PASS

```
== basic (asan+ubsan)
== hidden (asan+ubsan)
PASS

```

Implemented the buddy allocator in `buddy.c` per the fixed `buddy.h` contract:

- Power-of-two block sizing with lowest-address, smallest-order allocation policy.
- Splitting keeps the lower half and frees the upper half.
- Coalescing on free using per-order free bitmaps.
- Hash bookkeeping maps allocated pointers back to block order.
- Tracks `free_bytes` and `largest_free`.
- Validates init arguments and handles NULL safely.

Also set `run.sh` to default `SRC=buddy.c` so it runs directly.

Validation:

```bash
./run.sh
# == basic (asan+ubsan)
# PASS
```

Additional ASan/UBSan stress and invalid-argument checks also passed.

File `buddy.c` as left by the model:

```
#include "buddy.h"

#include <stdint.h>
#include <stdlib.h>

#define HASH_TOMB ((size_t)-1)
#define INITIAL_HASH_CAP 16

typedef struct {
    uint64_t *bits;
    size_t nwords;
    size_t count;
} bset_t;

struct buddy {
    void *arena;
    size_t size;
    size_t min_block;
    size_t shift_min;
    size_t max_order;
    size_t free_bytes;

    bset_t *sets;

    size_t *hkey;
    size_t *hval;
    size_t hcap;
    size_t hcount;
    size_t hused;
};

static int is_pow2(size_t x) {
    return x != 0 && (x & (x - 1)) == 0;
}

static int ctz64(uint64_t x) {
#if defined(__GNUC__) || defined(__clang__)
    if (x == 0) return 64;
    return __builtin_ctzll((unsigned long long)x);
#else
    int n = 0;
    while (x != 0 && (x & 1) == 0) {
        x >>= 1;
        n++;
    }
    return x == 0 ? 64 : n;
#endif
}

static size_t hash_mix(size_t x) {
    uint64_t v = (uint64_t)x;
    v ^= v >> 33;
    v *= 0xff51afd7ed558ccdULL;
    v ^= v >> 33;
    v *= 0xc4ceb9fe1a85ec53ULL;
    v ^= v >> 33;
    return (size_t)v;
}

static int bs_test(const buddy_t *b, size_t order, size_t idx) {
    const bset_t *s = &b->sets[order];
    return (int)((s->bits[idx >> 6] >> (idx & 63)) & 1);
}

static void bs_set(buddy_t *b, size_t order, size_t idx) {
    bset_t *s = &b->sets[order];
    uint64_t bit = (uint64_t)1 << (idx & 63);
    if ((s->bits[idx >> 6] & bit) == 0) {
        s->bits[idx >> 6] |= bit;
        s->count++;
        b->free_bytes += b->min_block << order;
    }
}

static void bs_clear(buddy_t *b, size_t order, size_t idx) {
    bset_t *s = &b->sets[order];
    uint64_t bit = (uint64_t)1 << (idx & 63);
    if ((s->bits[idx >> 6] & bit) != 0) {
        s->bits[idx >> 6] &= ~bit;
        s->count--;
        b->free_bytes -= b->min_block << order;
    }
}

static int bs_find(const buddy_t *b, size_t order, size_t *idx) {
    const bset_t *s = &b->sets[order];
    if (s->count == 0) return 0;
    for (size_t w = 0; w < s->nwords; w++) {
        uint64_t x = s->bits[w];
        if (x != 0) {
            *idx = w * 64 + (size_t)ctz64(x);
            return 1;
        }
    }
    return 0;
}

static void hash_insert_raw(size_t *keys, size_t *vals, size_t cap, size_t key, size_t val) {
    size_t mask = cap - 1;
    size_t i = hash_mix(key) & mask;
    while (keys[i] != 0) i = (i + 1) & mask;
    keys[i] = key;
    vals[i] = val;
}

static int hash_rehash(buddy_t *b, size_t newcap) {
    if (newcap <= b->hcap) return 0;
    size_t *keys = calloc(newcap, sizeof(size_t));
    size_t *vals = malloc(newcap * sizeof(size_t));
    if (keys == NULL || vals == NULL) {
        free(keys);
        free(vals);
        return 0;
    }
    for (size_t i = 0; i < b->hcap; i++) {
        size_t k = b->hkey[i];
        if (k != 0 && k != HASH_TOMB) hash_insert_raw(keys, vals, newcap, k, b->hval[i]);
    }
    free(b->hkey);
    free(b->hval);
    b->hkey = keys;
    b->hval = vals;
    b->hcap = newcap;
    b->hused = b->hcount;
    return 1;
}

static int hash_put(buddy_t *b, size_t key, size_t val) {
    if ((b->hused + 1) * 4 >= b->hcap * 3) {
        if (!hash_rehash(b, b->hcap * 2)) return 0;
    }
    size_t mask = b->hcap - 1;
    size_t i = hash_mix(key) & mask;
    size_t tomb = (size_t)-1;
    while (b->hkey[i] != 0) {
        if (b->hkey[i] == key) {
            b->hval[i] = val;
            return 1;
        }
        if (b->hkey[i] == HASH_TOMB && tomb == (size_t)-1) tomb = i;
        i = (i + 1) & mask;
    }
    if (tomb != (size_t)-1) {
        b->hkey[tomb] = key;
        b->hval[tomb] = val;
        b->hcount++;
    } else {
        b->hkey[i] = key;
        b->hval[i] = val;
        b->hcount++;
        b->hused++;
    }
    return 1;
}

static int hash_get(const buddy_t *b, size_t key, size_t *val) {
    size_t mask = b->hcap - 1;
    size_t i = hash_mix(key) & mask;
    while (b->hkey[i] != 0) {
        if (b->hkey[i] == key) {
            *val = b->hval[i];
            return 1;
        }
        i = (i + 1) & mask;
    }
    return 0;
}

static void hash_del(buddy_t *b, size_t key) {
    size_t mask = b->hcap - 1;
    size_t i = hash_mix(key) & mask;
    while (b->hkey[i] != 0) {
        if (b->hkey[i] == key) {
            b->hkey[i] = HASH_TOMB;
            b->hcount--;
            return;
        }
        i = (i + 1) & mask;
    }
}

static void free_bookkeeping(buddy_t *b) {
    if (b == NULL) return;
    if (b->sets != NULL) {
        for (size_t o = 0; o <= b->max_order; o++) free(b->sets[o].bits);
        free(b->sets);
    }
    free(b->hkey);
    free(b->hval);
    free(b);
}

buddy_t *buddy_init(void *arena, size_t size, size_t min_block) {
    if (arena == NULL || !is_pow2(size) || !is_pow2(min_block) ||
        min_block < 16 || size < min_block) {
        return NULL;
    }

    buddy_t *b = calloc(1, sizeof(*b));
    if (b == NULL) return NULL;

    b->arena = arena;
    b->size = size;
    b->min_block = min_block;

    size_t v = min_block;
    while (v > 1) {
        v >>= 1;
        b->shift_min++;
    }
    size_t diff = size / min_block;
    while (diff > 1) {
        diff >>= 1;
        b->max_order++;
    }

    b->sets = calloc(b->max_order + 1, sizeof(*b->sets));
    if (b->sets == NULL) {
        free(b);
        return NULL;
    }

    for (size_t o = 0; o <= b->max_order; o++) {
        size_t step = min_block << o;
        size_t nblocks = size / step;
        size_t words = (nblocks + 63) / 64;
        b->sets[o].bits = calloc(words, sizeof(uint64_t));
        if (b->sets[o].bits == NULL) {
            for (size_t j = 0; j < o; j++) free(b->sets[j].bits);
            free(b->sets);
            free(b);
            return NULL;
        }
        b->sets[o].nwords = words;
        b->sets[o].count = 0;
    }

    b->hcap = INITIAL_HASH_CAP;
    b->hkey = calloc(b->hcap, sizeof(size_t));
    b->hval = malloc(b->hcap * sizeof(size_t));
    if (b->hkey == NULL || b->hval == NULL) {
        free(b->hkey);
        free(b->hval);
        for (size_t o = 0; o <= b->max_order; o++) free(b->sets[o].bits);
        free(b->sets);
        free(b);
        return NULL;
    }

    bs_set(b, b->max_order, 0);
    return b;
}

void *buddy_alloc(buddy_t *b, size_t n) {
    if (b == NULL || n == 0 || n > b->size) return NULL;

    size_t need = b->min_block;
    size_t target = 0;
    while (need < n) {
        need <<= 1;
        target++;
        if (need > b->size) return NULL;
    }
    if (target > b->max_order) return NULL;

    for (size_t o = target; o <= b->max_order; o++) {
        size_t idx;
        if (!bs_find(b, o, &idx)) continue;

        size_t offset = idx << (b->shift_min + o);

        if (!hash_put(b, offset + 1, target)) return NULL;
        bs_clear(b, o, idx);

        size_t cur_order = o;
        while (cur_order > target) {
            cur_order--;
            size_t half = b->min_block << cur_order;
            size_t upper = offset + half;
            size_t uidx = upper >> (b->shift_min + cur_order);
            bs_set(b, cur_order, uidx);
        }
        return (char *)b->arena + offset;
    }

    return NULL;
}

void buddy_free(buddy_t *b, void *p) {
    if (b == NULL || p == NULL) return;

    uintptr_t base = (uintptr_t)b->arena;
    uintptr_t q = (uintptr_t)p;
    if (q < base || q - base >= b->size) return;

    size_t offset = q - base;
    size_t order;
    if (!hash_get(b, offset + 1, &order)) return;
    hash_del(b, offset + 1);

    size_t cur_off = offset;
    size_t cur_order = order;
    size_t step = b->min_block << cur_order;

    while (step < b->size) {
        size_t buddy;
        if ((cur_off & step) == 0) {
            if (cur_off + step >= b->size) break;
            buddy = cur_off + step;
        } else {
            if (cur_off < step) break;
            buddy = cur_off - step;
        }

        size_t bidx = buddy >> (b->shift_min + cur_order);
        if (!bs_test(b, cur_order, bidx)) break;

        bs_clear(b, cur_order, bidx);
        if (buddy < cur_off) cur_off = buddy;
        step <<= 1;
        cur_order++;
    }

    size_t midx = cur_off >> (b->shift_min + cur_order);
    bs_set(b, cur_order, midx);
}

size_t buddy_free_bytes(const buddy_t *b) {
    return b == NULL ? 0 : b->free_bytes;
}

size_t buddy_largest_free(const buddy_t *b) {
    if (b == NULL) return 0;
    for (size_t o = b->max_order + 1; o-- > 0;) {
        if (b->sets[o].count != 0) return b->min_block << o;
    }
    return 0;
}

void buddy_destroy(buddy_t *b) {
    free_bookkeeping(b);
}
```
