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

Done. The buddy allocator is fully implemented in `/work/buddy.c` (contract in `buddy.h` untouched; tests untouched).

**Implementation summary:**
- **Data structures:** per-order sorted free-block offset lists (`flist_t`) plus a sorted record list of allocated blocks (offset + order), so block size is recoverable from the pointer alone (`p - arena` gives the offset; the record gives the order). All bookkeeping (lists, records) is malloc'd, not stored in the arena.
- **`buddy_init`:** validates arena/size/min_block (powers of two, `min_block >= 16`, `size >= min_block`), builds one root free block of order `log2(size)`; returns NULL on invalid args or allocation failure.
- **`buddy_alloc`:** rejects `n == 0` / `n > size`; rounds `n` up to a power of two (never below `min_block`); picks the smallest order that fits, then the lowest-address free block of that order; splits downward keeping the lower half and freeing upper halves; records the allocated block.
- **`buddy_free`:** NULL/no-op for NULL; only accepts pointers that are block starts of live allocations; removes the record, then repeatedly merges with the buddy (buddy free at the same order) while possible, finally inserting the (possibly merged) block into its order's free list. Interior pointers / double frees / foreign pointers are safely ignored.
- **`buddy_free_bytes` / `buddy_largest_free` / `buddy_destroy`:** straightforward scans of the free lists; destroy frees all bookkeeping.

**Verification:** `SRC=./buddy.c ./run.sh` → PASS (ASan+UBSan); with `TSAN=1` also PASS; no compiler warnings under `-Wall -Wextra`. Additionally ran (outside the project, in /tmp): a 20k-op randomized stress test (alloc/free with alignment, disjointness, `free_bytes + Σ allocated == size` invariants checked after every op), edge cases (interior/foreign/double frees, `min_block == size`, invalid init args), and a policy test (lowest-address / smallest-fitting-order, e.g. `OFF(d)==8` after the basic sequence, `OFF(p5)==0` for the lowest free block).

Note: `run.sh` uses `set -u` and requires `SRC` in the environment (e.g. `SRC=./buddy.c ./run.sh`).

File `buddy.c` as left by the model:

```
/* Buddy allocator over a caller-provided arena (C17).
 *
 * Invariants (offsets are relative to the arena base):
 *  - the arena is split into blocks; a block of order k has size 2^k,
 *  - block (k, i) spans offsets [i*2^k, (i+1)*2^k) and its buddy is
 *    (k, i^1),
 *  - free blocks are kept in per-order sorted lists of offsets,
 *  - allocated blocks are kept in a sorted record list (offset + order).
 */
#include "buddy.h"

#include <stdlib.h>
#include <string.h>

/* ------------------------------------------------------------------ */
/* data structures                                                    */
/* ------------------------------------------------------------------ */

/* Sorted list of offsets of free blocks of one order. */
typedef struct {
    size_t *off;
    size_t count;
    size_t cap;
} flist_t;

/* A currently allocated block: its offset in the arena and its order. */
typedef struct {
    size_t off;
    int order;
} arec_t;

struct buddy {
    void *arena;
    size_t size;
    int K;          /* log2(size) */
    int min_order; /* log2(min_block) */
    flist_t *flist; /* flist[k - min_order]: free blocks of order k */
    arec_t *allocs; /* allocated blocks, sorted by off */
    size_t alloc_cap;
    size_t nalloc;
};

/* ------------------------------------------------------------------ */
/* helpers                                                            */
/* ------------------------------------------------------------------ */

static int is_pow2(size_t x) {
    return x != 0 && (x & (x - 1)) == 0;
}

static int ilog2(size_t x) {
    int k = 0;
    while (x > 1) {
        x >>= 1;
        k++;
    }
    return k;
}

/* index of the first offset >= off in a sorted list */
static size_t flist_lower(const flist_t *f, size_t off) {
    size_t lo = 0, hi = f->count;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (f->off[mid] < off)
            lo = mid + 1;
        else
            hi = mid;
    }
    return lo;
}

static int flist_find(const flist_t *f, size_t off) {
    size_t pos = flist_lower(f, off);
    return pos < f->count && f->off[pos] == off;
}

static void flist_add(flist_t *f, size_t off) {
    size_t pos = flist_lower(f, off);
    memmove(&f->off[pos + 1], &f->off[pos], (f->count - pos) * sizeof(size_t));
    f->off[pos] = off;
    f->count++;
}

static void flist_remove(flist_t *f, size_t off) {
    size_t pos = flist_lower(f, off);
    /* off is known to be present */
    memmove(&f->off[pos], &f->off[pos + 1], (f->count - pos - 1) * sizeof(size_t));
    f->count--;
}

/* index of the first offset >= off among the allocated records */
static size_t arec_lower(const buddy_t *b, size_t off) {
    size_t lo = 0, hi = b->nalloc;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (b->allocs[mid].off < off)
            lo = mid + 1;
        else
            hi = mid;
    }
    return lo;
}

/* returns the index of the record for off, or (size_t)-1 */
static size_t arec_find_index(const buddy_t *b, size_t off) {
    size_t pos = arec_lower(b, off);
    if (pos < b->nalloc && b->allocs[pos].off == off)
        return pos;
    return (size_t)-1;
}

static void arec_add(buddy_t *b, size_t off, int order) {
    size_t pos = arec_lower(b, off);
    memmove(&b->allocs[pos + 1], &b->allocs[pos],
            (b->nalloc - pos) * sizeof(arec_t));
    b->allocs[pos].off = off;
    b->allocs[pos].order = order;
    b->nalloc++;
}

static void arec_remove(buddy_t *b, size_t off) {
    size_t pos = arec_lower(b, off);
    /* off is known to be present */
    memmove(&b->allocs[pos], &b->allocs[pos + 1],
            (b->nalloc - pos - 1) * sizeof(arec_t));
    b->nalloc--;
}

/* ------------------------------------------------------------------ */
/* public API                                                        */
/* ------------------------------------------------------------------ */

buddy_t *buddy_init(void *arena, size_t size, size_t min_block) {
    if (arena == NULL || !is_pow2(size) || !is_pow2(min_block) ||
        min_block < 16 || size < min_block)
        return NULL;

    buddy_t *b = calloc(1, sizeof(*b));
    if (b == NULL)
        return NULL;
    b->arena = arena;
    b->size = size;
    b->K = ilog2(size);
    b->min_order = ilog2(min_block);

    int norders = b->K - b->min_order + 1;
    b->flist = calloc((size_t)norders, sizeof(flist_t));
    /* upper bound on the number of blocks that can exist at once */
    size_t maxb = size / min_block;
    b->alloc_cap = maxb;
    b->allocs = calloc(maxb ? maxb : 1, sizeof(arec_t));
    if (b->flist == NULL || b->allocs == NULL) {
        free(b->flist);
        free(b->allocs);
        free(b);
        return NULL;
    }
    for (int i = 0; i < norders; i++) {
        b->flist[i].off = malloc(maxb * sizeof(size_t));
        if (b->flist[i].off == NULL) {
            for (int j = 0; j < i; j++)
                free(b->flist[j].off);
            free(b->flist);
            free(b->allocs);
            free(b);
            return NULL;
        }
        b->flist[i].cap = maxb;
    }

    /* the whole arena is one free block of order K */
    flist_add(&b->flist[b->K - b->min_order], 0);

    return b;
}

void *buddy_alloc(buddy_t *b, size_t n) {
    if (b == NULL || n == 0 || n > b->size)
        return NULL;

    /* round n up to a power of two, but never below min_block */
    size_t min_block = (size_t)1 << b->min_order;
    size_t need = (n > min_block) ? n : min_block;
    size_t sz = 1;
    while (sz < need)
        sz <<= 1;
    int m = ilog2(sz); /* target order: block of size sz is required */

    /* smallest order k >= m that has a free block */
    int k = m;
    while (k <= b->K && b->flist[k - b->min_order].count == 0)
        k++;
    if (k > b->K)
        return NULL;

    /* lowest-address free block of that order */
    flist_t *f = &b->flist[k - b->min_order];
    size_t off = f->off[0];
    flist_remove(f, off);

    /* split down to order m: keep the lower half, free the upper half */
    int cur = k;
    while (cur > m) {
        size_t half = (size_t)1 << (cur - 1);
        flist_add(&b->flist[(cur - 1) - b->min_order], off + half);
        cur--;
    }

    arec_add(b, off, m);
    return (char *)b->arena + off;
}

void buddy_free(buddy_t *b, void *p) {
    if (b == NULL || p == NULL)
        return;

    size_t o = (size_t)((const char *)p - (const char *)b->arena);
    size_t pos = arec_find_index(b, o);
    if (pos == (size_t)-1)
        return; /* not the start of an allocated block */

    /* the block leaves the allocated set */
    int k = b->allocs[pos].order;
    arec_remove(b, o);

    /* merge with the buddy repeatedly while the buddy is entirely free */
    for (;;) {
        size_t i = o >> k;
        size_t bo = ((i ^ 1) << k);
        flist_t *f = &b->flist[k - b->min_order];
        if (!flist_find(f, bo))
            break;
        flist_remove(f, bo);
        if (o > bo)
            o = bo;
        k++;
    }

    /* the (possibly merged) block is free at order k */
    flist_add(&b->flist[k - b->min_order], o);
}

size_t buddy_free_bytes(const buddy_t *b) {
    if (b == NULL)
        return 0;
    size_t total = 0;
    for (int k = b->min_order; k <= b->K; k++) {
        const flist_t *f = &b->flist[k - b->min_order];
        total += f->count * ((size_t)1 << k);
    }
    return total;
}

size_t buddy_largest_free(const buddy_t *b) {
    if (b == NULL)
        return 0;
    size_t best = 0;
    for (int k = b->min_order; k <= b->K; k++) {
        if (b->flist[k - b->min_order].count > 0)
            best = (size_t)1 << k;
    }
    return best;
}

void buddy_destroy(buddy_t *b) {
    if (b == NULL)
        return;
    if (b->flist != NULL) {
        for (int i = 0; i <= b->K - b->min_order; i++)
            free(b->flist[i].off);
        free(b->flist);
    }
    free(b->allocs);
    free(b);
}

```
