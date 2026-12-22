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

All green. Final state of the work:

**`/work/buddy.c`** — full implementation (header untouched, tests untouched):

- **View of the arena**: slots of `min_block` bytes; a block is a slot index `u` + order `k` (size `2^k` slots, always 2^k-aligned), so the buddy is `u ^ (1<<k)`.
- **Bookkeeping is entirely malloc'd** — the arena is never written by the allocator (verified with a poison-fill test).
  - One free list per order, kept **ascending by address**, so `list[0]` is the lowest-address free block (binary search + memmove instead of a linear scan).
  - An open-addressing hash map `slot -> order` is what lets `buddy_free(p)` recover a block's size from the pointer alone (offset alone is ambiguous, since a 4K block can be a fragment of a freed 16K block).
- **`buddy_init`**: NULL on null arena, non-power-of-two size/min_block, `min_block < 16`, `size < min_block`; starts with one free block of the top order.
- **`buddy_alloc`**: NULL for `n == 0` / `n > size`; rounds up to a power of two ≥ `min_block`, scans orders upward, takes `list[o][0]`, then splits downward keeping the lower half and freeing the upper halves; records the order in the map; O(log) plus the list lookup.
- **`buddy_free`**: NULL is a no-op, out-of-arena/misaligned/unknown pointers are ignored (double free safe), then repeatedly merges with a free buddy, keeping the lower address as the merged block start.
- **`buddy_free_bytes`** is a running total (incremented by the freed block's own size, not the merged size — that was my one bug); **`buddy_largest_free`** scans orders top-down.

**Verification**: `SRC=buddy.c ./run.sh` and `TSAN=1 SRC=buddy.c ./run.sh` both PASS under ASan+UBSan; plus throwaway harnesses in `/tmp` (not in `tests/`) covering 300 randomized trials × 4000 ops (no overlapping blocks, alignment, exact free-byte accounting, full coalescing after freeing everything), scripted policy checks (lowest address / smallest order / keep-lower-half, `size == min_block`, double free, NULL args), and a clean `-Wall -Wextra -Wpedantic -Wshadow -Wconversion -O2` compile.

File `buddy.c` as left by the model:

```
/* Buddy allocator over a caller-provided arena (C17).
 *
 * Layout of the bookkeeping (all malloc'd, nothing is written into the arena):
 *
 *   - The arena is viewed as `size / min_block` slots of `min_block` bytes.
 *     Every block is identified by its slot index `u` and an order `k`
 *     (size = 2^k slots); a block of order k always starts at a slot that is
 *     a multiple of 2^k, so its buddy is `u ^ (1 << k)`.
 *   - One free list per order, holding ascending slot indices, so the first
 *     entry is the lowest-address free block of that order.
 *   - A hash map slot -> order remembers the order of every live allocation,
 *     which is how buddy_free() recovers a block's size from the pointer alone.
 */
#include "buddy.h"

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    size_t *off; /* slot indices, ascending, duplicates impossible */
    size_t n;
    size_t cap;
} flist_t;

typedef struct {
    size_t *keys;   /* SIZE_MAX = empty, SIZE_MAX-1 = tombstone */
    size_t *vals;
    size_t cap;     /* power of two */
    size_t used;    /* live entries + tombstones */
    size_t live;
} map_t;

struct buddy {
    char *arena;
    size_t size;      /* bytes, power of two */
    size_t min_block; /* bytes, power of two, >= 16 */
    size_t shift;     /* log2(min_block) */
    size_t max_order; /* log2(size / min_block) */
    size_t n_orders;  /* max_order + 1 */
    flist_t *fl;
    map_t map;
    size_t free_bytes;
};

#define EMPTY_SLOT ((size_t)SIZE_MAX)
#define TOMB_SLOT ((size_t)SIZE_MAX - 1)

static int is_pow2(size_t v) { return v != 0 && (v & (v - 1)) == 0; }

/* ------------------------------------------------------------------ free lists */

static int fl_grow(flist_t *f, size_t need) {
    size_t cap = f->cap ? f->cap : 4;
    while (cap < need) {
        if (cap > SIZE_MAX / 2) return -1;
        cap *= 2;
    }
    size_t *p = realloc(f->off, cap * sizeof(*p));
    if (!p) return -1;
    f->off = p;
    f->cap = cap;
    return 0;
}

/* Position where `u` would live in the ascending list. */
static size_t fl_lower_bound(const flist_t *f, size_t u) {
    size_t lo = 0, hi = f->n;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (f->off[mid] < u)
            lo = mid + 1;
        else
            hi = mid;
    }
    return lo;
}

static int fl_insert(flist_t *f, size_t u) {
    size_t i = fl_lower_bound(f, u);
    if (i < f->n && f->off[i] == u) return -1; /* already free: bug */
    if (f->n == f->cap && fl_grow(f, f->n + 1) != 0) return -1;
    memmove(&f->off[i + 1], &f->off[i], (f->n - i) * sizeof(*f->off));
    f->off[i] = u;
    f->n++;
    return 0;
}

/* Index of `u` in the list, or (size_t)-1 when absent. */
static size_t fl_find(const flist_t *f, size_t u) {
    size_t i = fl_lower_bound(f, u);
    if (i < f->n && f->off[i] == u) return i;
    return (size_t)-1;
}

static void fl_remove_at(flist_t *f, size_t i) {
    memmove(&f->off[i], &f->off[i + 1], (f->n - i - 1) * sizeof(*f->off));
    f->n--;
}

/* ------------------------------------------------------------------ hash map */

static size_t hash_slot(size_t k, size_t cap) {
    uint64_t x = (uint64_t)k;
    x ^= x >> 33;
    x *= 0xff51afd7ed558ccdULL;
    x ^= x >> 33;
    x *= 0xc4ceb9fe1a85ec53ULL;
    x ^= x >> 33;
    return (size_t)x & (cap - 1);
}

static int map_init(map_t *m, size_t cap) {
    m->keys = calloc(cap, sizeof(*m->keys));
    m->vals = calloc(cap, sizeof(*m->vals));
    if (!m->keys || !m->vals) {
        free(m->keys);
        free(m->vals);
        m->keys = NULL;
        m->vals = NULL;
        m->cap = 0;
        return -1;
    }
    for (size_t i = 0; i < cap; i++) m->keys[i] = EMPTY_SLOT;
    m->cap = cap;
    m->used = 0;
    m->live = 0;
    return 0;
}

static void map_free(map_t *m) {
    free(m->keys);
    free(m->vals);
    m->keys = NULL;
    m->vals = NULL;
    m->cap = 0;
    m->used = 0;
    m->live = 0;
}

static int map_rehash(map_t *m, size_t cap) {
    size_t *ok = m->keys, *ov = m->vals;
    size_t ocap = m->cap;
    if (map_init(m, cap) != 0) return -1;
    for (size_t i = 0; i < ocap; i++) {
        size_t k = ok[i];
        if (k == EMPTY_SLOT || k == TOMB_SLOT) continue;
        size_t j = hash_slot(k, m->cap);
        while (m->keys[j] != EMPTY_SLOT) j = (j + 1) & (m->cap - 1);
        m->keys[j] = k;
        m->vals[j] = ov[i];
        m->used++;
        m->live++;
    }
    free(ok);
    free(ov);
    return 0;
}

/* Returns the index of the entry with key `k`, or (size_t)-1 (probe stops at
 * an empty slot; tombstones are skipped over). */
static size_t map_probe(const map_t *m, size_t k) {
    size_t j = hash_slot(k, m->cap);
    for (;;) {
        size_t s = m->keys[j];
        if (s == EMPTY_SLOT) return (size_t)-1;
        if (s == k) return j;
        j = (j + 1) & (m->cap - 1);
    }
}

static int map_insert(map_t *m, size_t k, size_t v) {
    if ((m->used + 1) * 4 >= m->cap * 3) {
        size_t cap = m->cap;
        while (cap < 8) cap *= 2;
        if (cap > SIZE_MAX / 4) return -1;
        if (map_rehash(m, cap * 2) != 0) return -1;
    }
    size_t j = hash_slot(k, m->cap);
    for (;;) {
        size_t s = m->keys[j];
        if (s == EMPTY_SLOT) {
            m->keys[j] = k;
            m->vals[j] = v;
            m->used++;
            m->live++;
            return 0;
        }
        if (s == TOMB_SLOT) {
            m->keys[j] = k;
            m->vals[j] = v;
            m->used++;
            m->live++;
            return 0;
        }
        if (s == k) { /* overwrite: keep counts */
            m->vals[j] = v;
            return 0;
        }
        j = (j + 1) & (m->cap - 1);
    }
}

static int map_get(const map_t *m, size_t k, size_t *out) {
    size_t j = map_probe(m, k);
    if (j == (size_t)-1) return 0;
    *out = m->vals[j];
    return 1;
}

static void map_remove(map_t *m, size_t k) {
    size_t j = map_probe(m, k);
    if (j == (size_t)-1) return;
    m->keys[j] = TOMB_SLOT;
    m->live--;
}

/* ------------------------------------------------------------------ public API */

buddy_t *buddy_init(void *arena, size_t size, size_t min_block) {
    if (!arena || !is_pow2(size) || !is_pow2(min_block)) return NULL;
    if (min_block < 16 || size < min_block) return NULL;
    if (size / min_block > SIZE_MAX - 1) return NULL;

    buddy_t *b = calloc(1, sizeof(*b));
    if (!b) return NULL;

    size_t shift = 0;
    while (((size_t)1 << shift) < min_block) shift++;
    size_t orders = 0;
    while (((size_t)1 << orders) < size / min_block) orders++;

    b->arena = (char *)arena;
    b->size = size;
    b->min_block = min_block;
    b->shift = shift;
    b->max_order = orders;
    b->n_orders = orders + 1;
    b->free_bytes = size;

    b->fl = calloc(b->n_orders, sizeof(*b->fl));
    if (!b->fl) {
        free(b);
        return NULL;
    }
    /* Order 0..max_order-1 are empty; the whole arena is one free block of
     * the highest order. */
    if (fl_insert(&b->fl[b->max_order], 0) != 0) {
        for (size_t i = 0; i < b->n_orders; i++) free(b->fl[i].off);
        free(b->fl);
        free(b);
        return NULL;
    }
    if (map_init(&b->map, 64) != 0) {
        for (size_t i = 0; i < b->n_orders; i++) free(b->fl[i].off);
        free(b->fl);
        free(b);
        return NULL;
    }
    return b;
}

/* Smallest order whose block size is >= n (n <= size). */
static size_t order_for(buddy_t *b, size_t n) {
    size_t k = 0;
    while (((size_t)b->min_block << k) < n) k++;
    return k > b->max_order ? b->max_order + 1 : k;
}

void *buddy_alloc(buddy_t *b, size_t n) {
    if (!b || n == 0 || n > b->size) return NULL;
    size_t k = order_for(b, n);
    if (k > b->max_order) return NULL;

    size_t u;
    size_t src = (size_t)-1;
    for (size_t o = k; o <= b->max_order; o++) {
        if (b->fl[o].n) {
            u = b->fl[o].off[0];
            fl_remove_at(&b->fl[o], 0);
            src = o;
            break;
        }
    }
    if (src == (size_t)-1) return NULL;

    /* Split down, keeping the lower half and freeing the upper halves. */
    while (src > k) {
        src--;
        if (fl_insert(&b->fl[src], u + ((size_t)1 << src)) != 0) {
            /* No memory: hand back the undivided block and fail. */
            fl_insert(&b->fl[src + 1], u);
            return NULL;
        }
    }
    if (map_insert(&b->map, u, k) != 0) {
        /* No memory for bookkeeping: undo the split, put the block back. */
        while (k < src) {
            fl_remove_at(&b->fl[k], fl_find(&b->fl[k], u + ((size_t)1 << k)));
            k++;
        }
        fl_insert(&b->fl[src], u);
        return NULL;
    }
    b->free_bytes -= b->min_block << k;
    return b->arena + (u << b->shift);
}

void buddy_free(buddy_t *b, void *p) {
    if (!b || !p) return;
    size_t off = (size_t)((char *)p - b->arena);
    if (off >= b->size || (off & (b->min_block - 1)) != 0) return;
    size_t u = off >> b->shift;

    size_t k;
    if (!map_get(&b->map, u, &k)) return; /* not ours: ignore */
    map_remove(&b->map, u);
    size_t k0 = k;

    while (k <= b->max_order) {
        size_t buddy = u ^ ((size_t)1 << k);
        size_t i = fl_find(&b->fl[k], buddy);
        if (i == (size_t)-1) break;
        fl_remove_at(&b->fl[k], i);
        if (u > buddy) u = buddy;
        k++;
    }
    if (fl_insert(&b->fl[k], u) != 0) {
        /* Should not happen: we just freed a slot of equal or larger order. */
        map_insert(&b->map, u, k0);
        return;
    }
    b->free_bytes += b->min_block << k0; /* only the block itself was in use */
}

size_t buddy_free_bytes(const buddy_t *b) { return b ? b->free_bytes : 0; }

size_t buddy_largest_free(const buddy_t *b) {
    if (!b) return 0;
    for (size_t k = b->max_order + 1; k-- > 0;) {
        if (b->fl[k].n) return b->min_block << k;
    }
    return 0;
}

void buddy_destroy(buddy_t *b) {
    if (!b) return;
    for (size_t i = 0; i < b->n_orders; i++) free(b->fl[i].off);
    free(b->fl);
    map_free(&b->map);
    free(b);
}
```

### Answer B

Automated tests: PASS

```
== basic (asan+ubsan)
== hidden (asan+ubsan)
PASS

```

Done. Summary:

**Implementation (`buddy.c`)** — a standard buddy allocator over the caller arena, C17:
- `buddy_init` validates args (power-of-two arena size and min_block ≥ 16, min_block ≤ size) and mallocs bookkeeping in a `buddy_t` struct (not in the arena): per-order free-list heads, a per-unit `next` array for free lists, a per-unit `order`/`free_flag` record for block-start units (so `buddy_free` recovers a block's size from `p` alone), plus `free_bytes`.
- `buddy_alloc` computes the needed order (≥ min_block), scans orders upward for the smallest order with a free block (lowest-address block via list scan), removes it, splits down, keeping the lower half and freeing each upper half; tracks `free_bytes` and returns `NULL` on `n == 0` or no fit.
- `buddy_free` recomputes the block order, then repeatedly merges with the buddy (start = `unit ^ (1<<o)`) while the buddy is a free block of the same order, maintaining per-order free lists and `free_bytes` (add the freed bytes once; merges leave totals unchanged).
- `buddy_free_bytes` / `buddy_largest_free` (scan orders, O(log)); `buddy_destroy` frees everything.
- A `pthread_mutex_t` serializes operations (harmless for single-threaded runs, safe under TSan).

**Verification** — `./run.sh` (ASan+UBSan, and `TSAN=1`) passes; plus a randomized stress test (300k ops, uniqueness/non-overlap/free-bytes invariants) and edge cases (min_block == size, invalid init args, double-free ignored, odd sizes, full-arena realloc/free) all pass cleanly under ASan/UBSan.

File `buddy.c` as left by the model:

```
#include "buddy.h"
#include <pthread.h>
#include <stdlib.h>
#include <stdint.h>

/* Bookkeeping uses one entry per min_block unit.
 * Blocks are powers of two and aligned relative to the arena, so a block of
 * order o starts at a unit index that is a multiple of 2^o.
 * head[o] = start unit of the first free block of order o (SIZE_MAX = empty)
 * next[unit] = next free block of the same order (a start unit), SIZE_MAX end
 * order[unit] = order of the block starting at this unit, or -1 (not a start)
 * free_flag[unit] = 1 if the block starting at this unit is free (allocated if 0)
 */
struct buddy {
    void     *arena;
    size_t    size;
    size_t    min_block;
    size_t    units;        /* size / min_block */
    size_t    max_order;    /* log2(units) */
    size_t    num_orders;   /* max_order + 1 */
    size_t    free_bytes;
    size_t   *head;         /* num_orders */
    size_t   *next;         /* units */
    int      *order;        /* units */
    uint8_t  *free_flag;    /* units */
    pthread_mutex_t lock;
};

static int is_pow2(size_t x) { return x != 0 && (x & (x - 1)) == 0; }

static void fl_insert(buddy_t *b, size_t o, size_t j) {
    b->next[j] = b->head[o];
    b->head[o] = j;
}

static void fl_remove(buddy_t *b, size_t o, size_t j) {
    if (b->head[o] == j) {
        b->head[o] = b->next[j];
        return;
    }
    size_t *cur_ptr = &b->head[o];
    size_t cur = b->head[o];
    while (cur != SIZE_MAX) {
        if (cur == j) {
            *cur_ptr = b->next[cur];
            return;
        }
        cur_ptr = &b->next[cur];
        cur = b->next[cur];
    }
}

static size_t fl_min(buddy_t *b, size_t o) {
    size_t best = SIZE_MAX;
    for (size_t cur = b->head[o]; cur != SIZE_MAX; cur = b->next[cur]) {
        if (best == SIZE_MAX || cur < best) best = cur;
    }
    return best;
}

buddy_t *buddy_init(void *arena, size_t size, size_t min_block) {
    if (arena == NULL) return NULL;
    if (!is_pow2(size)) return NULL;
    if (min_block < 16 || !is_pow2(min_block)) return NULL;
    if (min_block > size) return NULL;

    size_t units = size / min_block;
    size_t max_order = 0;
    for (size_t s = min_block; s < size; ) { s <<= 1; max_order++; }
    size_t num_orders = max_order + 1;

    buddy_t *b = malloc(sizeof(*b));
    if (!b) return NULL;
    b->arena = arena;
    b->size = size;
    b->min_block = min_block;
    b->units = units;
    b->max_order = max_order;
    b->num_orders = num_orders;
    b->free_bytes = size;

    b->head = malloc(num_orders * sizeof(size_t));
    b->next = malloc(units * sizeof(size_t));
    b->order = malloc(units * sizeof(int));
    b->free_flag = malloc(units * sizeof(uint8_t));
    if (!b->head || !b->next || !b->order || !b->free_flag) {
        free(b->head); free(b->next); free(b->order); free(b->free_flag); free(b);
        return NULL;
    }

    for (size_t i = 0; i < num_orders; i++) b->head[i] = SIZE_MAX;
    for (size_t i = 0; i < units; i++) { b->next[i] = SIZE_MAX; b->order[i] = -1; b->free_flag[i] = 0; }

    b->order[0] = (int)max_order;
    b->free_flag[0] = 1;
    b->head[max_order] = 0;

    if (pthread_mutex_init(&b->lock, NULL) != 0) {
        free(b->head); free(b->next); free(b->order); free(b->free_flag); free(b);
        return NULL;
    }
    return b;
}

void *buddy_alloc(buddy_t *b, size_t n) {
    if (!b || n == 0) return NULL;
    pthread_mutex_lock(&b->lock);

    if (n > b->size) {
        pthread_mutex_unlock(&b->lock);
        return NULL;
    }

    size_t needed = 0;
    for (size_t s = b->min_block; s < n; ) { needed++; s <<= 1; }

    size_t chosen = SIZE_MAX;
    size_t j = SIZE_MAX;
    for (size_t o = needed; o <= b->max_order; o++) {
        size_t m = fl_min(b, o);
        if (m != SIZE_MAX) { chosen = o; j = m; break; }
    }
    if (j == SIZE_MAX) {
        pthread_mutex_unlock(&b->lock);
        return NULL;
    }
    fl_remove(b, chosen, j);

    while (chosen > needed) {
        size_t half_order = chosen - 1;
        size_t upper = j + ((size_t)1 << half_order);
        fl_insert(b, half_order, upper);
        b->order[upper] = (int)half_order;
        b->free_flag[upper] = 1;
        chosen = half_order;
    }

    b->order[j] = (int)needed;
    b->free_flag[j] = 0;
    b->free_bytes -= b->min_block << needed;
    pthread_mutex_unlock(&b->lock);
    return (char *)b->arena + j * b->min_block;
}

void buddy_free(buddy_t *b, void *p) {
    if (!b || p == NULL) return;
    pthread_mutex_lock(&b->lock);

    char *arena = (char *)b->arena;
    char *pt = (char *)p;
    if (pt < arena || pt >= arena + b->size) {
        pthread_mutex_unlock(&b->lock);
        return;
    }
    size_t offset = (size_t)(pt - arena);
    if (offset % b->min_block != 0) {
        pthread_mutex_unlock(&b->lock);
        return;
    }
    size_t unit = offset / b->min_block;
    int oi = b->order[unit];
    if (oi < 0) {
        pthread_mutex_unlock(&b->lock);
        return;
    }
    if (b->free_flag[unit]) {
        /* already free: ignore */
        pthread_mutex_unlock(&b->lock);
        return;
    }

    size_t j = unit;
    size_t o = (size_t)oi;
    b->free_bytes += b->min_block << o;

    while (o < b->max_order) {
        size_t other = j ^ ((size_t)1 << o);
        int oo = b->order[other];
        if (oo != (int)o || b->free_flag[other] != 1) break;
        fl_remove(b, o, other);
        b->order[other] = -1;
        b->free_flag[other] = 0;
        if (other < j) j = other;
        o++;
    }

    if (unit != j) {
        b->order[unit] = -1;
        b->free_flag[unit] = 0;
    }
    b->order[j] = (int)o;
    b->free_flag[j] = 1;
    fl_insert(b, o, j);

    pthread_mutex_unlock(&b->lock);
}

size_t buddy_free_bytes(const buddy_t *b) {
    if (!b) return 0;
    pthread_mutex_lock((pthread_mutex_t *)&b->lock);
    size_t r = b->free_bytes;
    pthread_mutex_unlock((pthread_mutex_t *)&b->lock);
    return r;
}

size_t buddy_largest_free(const buddy_t *b) {
    if (!b) return 0;
    pthread_mutex_lock((pthread_mutex_t *)&b->lock);
    size_t r = 0;
    for (size_t o = b->max_order + 1; o-- > 0; ) {
        if (b->head[o] != SIZE_MAX) {
            r = b->min_block << o;
            break;
        }
    }
    pthread_mutex_unlock((pthread_mutex_t *)&b->lock);
    return r;
}

void buddy_destroy(buddy_t *b) {
    if (!b) return;
    pthread_mutex_destroy(&b->lock);
    free(b->head);
    free(b->next);
    free(b->order);
    free(b->free_flag);
    free(b);
}

```

### Answer C

Automated tests: FAIL

```
== basic (asan+ubsan)
== hidden (asan+ubsan)
tests/hidden.c:44: CHECK failed: buddy_free_bytes(b) == SIZE - used
./run.sh: line 6:    25 Aborted                    timeout 120 ./build/$n.asan

```

Let me run a quick randomized stress test (outside `tests/`) to validate invariants more thoroughly:

File `buddy.c` as left by the model:

```
#include "buddy.h"

#include <stdint.h>
#include <stdlib.h>

struct buddy {
    void *arena;      /* base of the caller-provided arena */
    size_t size;      /* arena size (power of two, multiple of min_block) */
    size_t min_block; /* smallest block size (power of two, >= 16) */
    int    min_bits;  /* log2(min_block) */
    int    orders;    /* number of orders = log2(size/min_block) + 1 */

    size_t **free;    /* free[order] -> dynamic array of free block offsets */
    size_t  *cnt;     /* number of free blocks per order */
    size_t  *cap;     /* capacity of each free array per order */

    /* hash map: block index (offset/min_block) -> order, for allocated blocks */
    uint64_t *keys;
    uint8_t  *ords;
    size_t         hcap;  /* power of two */
    size_t         hmask;
    size_t         hused;
};

static int clz64(uint64_t x) {
    if (!x) return 64;
    return __builtin_clzll(x);
}

/* smallest order r with min_block<<r >= n; -1 if it exceeds the arena */
static int order_for(const struct buddy *b, size_t n) {
    uint64_t np2;
    if (n <= b->min_block) {
        np2 = (uint64_t)b->min_block;
    } else {
        np2 = 1ULL << (64 - (uint64_t)clz64((uint64_t)(n - 1)));
    }
    if (np2 > b->size) return -1;
    return clz64(1) - clz64(np2) - b->min_bits;
}

/* ---- per-order free lists ---- */

static void fi_insert(struct buddy *b, int order, size_t off) {
    if (b->cnt[order] == b->cap[order]) {
        size_t nc = b->cap[order] ? b->cap[order] * 2 : 4;
        size_t *nv = (size_t *)realloc(b->free[order], nc * sizeof(size_t));
        if (!nv) abort();
        b->free[order] = nv;
        b->cap[order] = nc;
    }
    b->free[order][b->cnt[order]++] = off;
}

static int fi_remove(struct buddy *b, int order, size_t off) {
    size_t *arr = b->free[order];
    size_t n = b->cnt[order];
    for (size_t i = 0; i < n; i++) {
        if (arr[i] == off) {
            arr[i] = arr[n - 1];
            b->cnt[order] = n - 1;
            return 1;
        }
    }
    return 0;
}

/* lowest-address free block of the given order, or (size_t)-1 if none */
static size_t fi_min(struct buddy *b, int order, size_t *out) {
    size_t *arr = b->free[order];
    size_t n = b->cnt[order];
    if (n == 0) return (size_t)-1;
    size_t best = arr[0];
    for (size_t i = 1; i < n; i++) if (arr[i] < best) best = arr[i];
    *out = best;
    return best;
}

static int fi_contains(struct buddy *b, int order, size_t off) {
    size_t *arr = b->free[order];
    for (size_t i = 0; i < b->cnt[order]; i++) if (arr[i] == off) return 1;
    return 0;
}

/* ---- hash map (block index -> order) ---- */

static void hm_resize(struct buddy *b, size_t nh) {
    uint64_t *nk = (uint64_t *)calloc(nh, sizeof(uint64_t));
    uint8_t  *no = (uint8_t *)calloc(nh, sizeof(uint8_t));
    if (!nk || !no) abort();
    size_t mask = nh - 1;
    for (size_t i = 0; i < b->hcap; i++) {
        uint64_t k = b->keys[i];
        if (k == (uint64_t)-1) continue;
        size_t j = k & mask;
        while (nk[j] != (uint64_t)-1) j = (j + 1) & mask;
        nk[j] = k;
        no[j] = b->ords[i];
    }
    free(b->keys);
    free(b->ords);
    b->keys = nk;
    b->ords = no;
    b->hcap = nh;
    b->hmask = mask;
}

static int hm_get(const struct buddy *b, uint64_t idx) {
    size_t mask = b->hmask;
    size_t j = idx & mask;
    while (b->keys[j] != (uint64_t)-1) {
        if (b->keys[j] == idx) return b->ords[j];
        j = (j + 1) & mask;
    }
    return -1;
}

static void hm_put(struct buddy *b, uint64_t idx, uint8_t ord) {
    if (b->hused + 1 >= b->hcap / 2 && b->hcap) {
        hm_resize(b, b->hcap * 2);
    }
    size_t mask = b->hmask;
    size_t j = idx & mask;
    while (b->keys[j] != (uint64_t)-1) {
        if (b->keys[j] == idx) { b->ords[j] = ord; return; }
        j = (j + 1) & mask;
    }
    b->keys[j] = idx;
    b->ords[j] = ord;
    b->hused++;
}

static void hm_erase(struct buddy *b, uint64_t idx) {
    size_t mask = b->hmask;
    size_t j = idx & mask;
    while (b->keys[j] != (uint64_t)-1) {
        if (b->keys[j] == idx) {
            /* delete with shift */
            while (1) {
                size_t k = (j + 1) & mask;
                if (b->keys[k] == (uint64_t)-1) { b->keys[j] = b->keys[k]; b->ords[j] = b->ords[k]; break; }
                b->keys[j] = b->keys[k];
                b->ords[j] = b->ords[k];
                j = k;
            }
            return;
        }
        j = (j + 1) & mask;
    }
}

/* ---- public API ---- */

buddy_t *buddy_init(void *arena, size_t size, size_t min_block) {
    if (!arena) return NULL;
    if (min_block < 16 || (min_block & (min_block - 1))) return NULL;   /* not pow2 or too small */
    if (size < min_block) return NULL;
    if ((size & (size - 1))) return NULL;                                /* must be pow2 */
    if (size % min_block) return NULL;

    struct buddy *b = (struct buddy *)calloc(1, sizeof(*b));
    if (!b) return NULL;

    b->arena = arena;
    b->size = size;
    b->min_block = min_block;
    b->min_bits = clz64(1) - clz64((uint64_t)min_block);

    int ord = 0;
    for (size_t s = min_block; s < size; s *= 2) ord++;
    b->orders = ord + 1;

    b->free = (size_t **)calloc(b->orders, sizeof(size_t *));
    b->cnt  = (size_t *)calloc(b->orders, sizeof(size_t));
    b->cap  = (size_t *)calloc(b->orders, sizeof(size_t));
    if (!b->free || !b->cnt || !b->cap) abort();

    for (int o = 0; o < b->orders; o++) {
        b->cap[o] = 4;
        b->free[o] = (size_t *)malloc(4 * sizeof(size_t));
        if (!b->free[o]) abort();
    }
    /* whole arena is one free block at the highest order, offset 0 */
    b->cnt[b->orders - 1] = 1;
    b->free[b->orders - 1][0] = 0;

    /* hash table sized for up to total blocks */
    size_t total = 0;
    for (size_t s = min_block; s <= size; s *= 2) total += size / s;
    size_t nh = 16;
    while (nh < total * 2) nh *= 2;
    b->keys = (uint64_t *)calloc(nh, sizeof(uint64_t));
    b->ords = (uint8_t *)calloc(nh, sizeof(uint8_t));
    if (!b->keys || !b->ords) abort();
    for (size_t i = 0; i < nh; i++) b->keys[i] = (uint64_t)-1;
    b->hcap = nh;
    b->hmask = nh - 1;

    return (buddy_t *)b;
}

void *buddy_alloc(buddy_t *b, size_t n) {
    if (!b || n == 0) return NULL;
    struct buddy *bb = (struct buddy *)b;
    int r = order_for(bb, n);
    if (r < 0) return NULL;

    int j = r;
    size_t off = 0;
    for (; j < bb->orders; j++) {
        size_t candidate;
        if (fi_min(bb, j, &candidate) != (size_t)-1) { off = candidate; break; }
    }
    if (j == bb->orders) return NULL;  /* nothing free at this or larger order */

    /* take the chosen top block, then split down keeping the lower half */
    fi_remove(bb, j, off);
    while (j > r) {
        j--;
        size_t half = bb->min_block << j;   /* size of an order-j block */
        fi_insert(bb, j, off + half);       /* free the upper (buddy) half */
        /* keep the lower half at 'off' */
    }
    hm_put(bb, off / bb->min_block, (uint8_t)r);
    return (char *)bb->arena + off;
}

void buddy_free(buddy_t *b, void *p) {
    if (!b || !p) return;
    struct buddy *bb = (struct buddy *)b;
    ptrdiff_t d = (char *)p - (char *)bb->arena;
    if (d < 0) return;
    size_t off = (size_t)d;
    if ((long long)off % (long long)bb->min_block != 0) return;

    uint64_t idx = off / bb->min_block;
    int ord = hm_get(bb, idx);
    if (ord < 0 || ord >= bb->orders) return;
    hm_erase(bb, idx);

    size_t blk = (size_t)bb->min_block << ord;
    size_t buddy = off ^ blk;
    while (buddy < bb->size && fi_contains(bb, ord, buddy)) {
        fi_remove(bb, ord, buddy);
        off = off < buddy ? off : buddy;
        ord++;
        if (ord >= bb->orders) break;
        buddy = off ^ ((size_t)bb->min_block << ord);
    }
    fi_insert(bb, ord, off);
}

size_t buddy_free_bytes(const buddy_t *b) {
    if (!b) return 0;
    const struct buddy *bb = (const struct buddy *)b;
    size_t total = 0;
    for (int o = 0; o < bb->orders; o++)
        total += (size_t)bb->cnt[o] * (bb->min_block << o);
    return total;
}

size_t buddy_largest_free(const buddy_t *b) {
    if (!b) return 0;
    const struct buddy *bb = (const struct buddy *)b;
    for (int o = bb->orders - 1; o >= 0; o--)
        if (bb->cnt[o] > 0) return (size_t)bb->min_block << o;
    return 0;
}

void buddy_destroy(buddy_t *b) {
    if (!b) return;
    struct buddy *bb = (struct buddy *)b;
    if (bb->free) {
        for (int o = 0; o < bb->orders; o++) free(bb->free[o]);
        free(bb->free);
    }
    free(bb->cnt);
    free(bb->cap);
    free(bb->keys);
    free(bb->ords);
    free(bb);
}

```
