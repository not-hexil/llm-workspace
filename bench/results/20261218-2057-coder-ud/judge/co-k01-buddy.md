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

All tests pass (ASan+UBSan and TSan), plus a 200k-operation randomized stress test verified alignment, free-byte accounting, and full coalescing.

## Summary

Implemented the buddy allocator in `/work/buddy.c` (~230 lines, C17), with all bookkeeping malloc'd outside the arena:

- **`buddy_init`** — validates arguments (power-of-two `size`/`min_block`, `min_block >= 16`, `size >= min_block`), computes the order count, and seeds the free list with the whole arena at the top order.
- **Free lists** — one malloc'd, address-sorted singly linked list per order (nodes allocated separately), so the head is always the lowest-address free block, matching the "lowest-address, smallest-fitting-order" policy.
- **`buddy_alloc`** — rounds `n` up to a power of two ≥ `min_block`, finds the smallest non-empty order ≥ target, splits down keeping the lower half and freeing upper halves back to their lists.
- **`buddy_free`** — recovers each block's order from `p` alone via a malloc'd open-addressing hash map (pointer → order, with tombstones and growth), then repeatedly merges with the buddy (`offset ^ block_size`) while the buddy is free, tracking the merged block's (lower) start address.
- **`buddy_free_bytes` / `buddy_largest_free` / `buddy_destroy`** — straightforward list walks / teardown.

One non-obvious bug caught during testing: after a merge the block's start address shifts to the lower half, so the next buddy must be computed from the merged block's offset, and the merged block (not the original pointer) inserted into the free list.

File `buddy.c` as left by the model:

```
#include "buddy.h"

#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>

/* --- helpers ---------------------------------------------------------- */

static size_t ctz_pow2(size_t x) { /* x != 0, power of two */
    size_t r = 0;
    while ((x & 1u) == 0) { x >>= 1; ++r; }
    return r;
}

static bool is_pow2(size_t x) { return x != 0 && (x & (x - 1)) == 0; }

/* --- bookkeeping (malloc'd, never inside the arena) -------------------- */

/* Per-order singly linked list of free blocks, kept sorted by address so
 * the head is always the lowest-address free block of that order. */
typedef struct fnode {
    void *p;
    struct fnode *next;
} fnode_t;

/* Open-addressing hash map: block pointer -> order. Tracks allocated
 * blocks so buddy_free can derive a block's size from p alone.
 * Slot markers: ptr == NULL -> empty; ptr == TOMB -> deleted. */
typedef struct {
    void **ptr;      /* slot markers / keys */
    size_t *order;   /* values */
    size_t cap;      /* power of two */
    size_t used;     /* occupied slots incl. tombstones */
} hmap_t;

#define HMAP_TOMB ((void *)1)

struct buddy {
    char *base;
    size_t size;       /* total arena size, power of two */
    size_t min_block;  /* smallest block size, power of two >= 16 */
    size_t norders;    /* log2(size/min_block) + 1 */
    fnode_t **free_list;
    hmap_t alloc_map;
};

static void hmap_init(hmap_t *m, size_t cap) {
    m->cap = cap;
    m->used = 0;
    m->ptr = calloc(cap, sizeof(void *));
    m->order = calloc(cap, sizeof(size_t));
}

static size_t hmap_slot(const hmap_t *m, void *p) {
    uint64_t h = (uint64_t)(uintptr_t)p * 0x9E3779B97F4A7C15ull;
    h ^= h >> 29;
    return (size_t)h & (m->cap - 1);
}

static bool hmap_find(const hmap_t *m, void *p, size_t *out) {
    size_t i = hmap_slot(m, p);
    while (m->ptr[i] != NULL) {
        if (m->ptr[i] == p) { *out = m->order[i]; return true; }
        i = (i + 1) & (m->cap - 1);
    }
    return false;
}

static bool hmap_insert(hmap_t *m, void *p, size_t order);

static void hmap_grow(hmap_t *m) {
    void **oldp = m->ptr;
    size_t *oldo = m->order;
    size_t oldcap = m->cap;
    hmap_init(m, oldcap * 2);
    for (size_t i = 0; i < oldcap; i++) {
        if (oldp[i] != NULL && oldp[i] != HMAP_TOMB) {
            hmap_insert(m, oldp[i], oldo[i]);
        }
    }
    free(oldp);
    free(oldo);
}

static bool hmap_insert(hmap_t *m, void *p, size_t order) {
    if ((m->used + 1) * 10 >= m->cap * 7) hmap_grow(m);
    size_t i = hmap_slot(m, p);
    while (m->ptr[i] != NULL) {
        if (m->ptr[i] == p) { m->order[i] = order; return true; }
        if (m->ptr[i] == HMAP_TOMB) {
            m->ptr[i] = p;
            m->order[i] = order;
            return true;
        }
        i = (i + 1) & (m->cap - 1);
    }
    m->ptr[i] = p;
    m->order[i] = order;
    m->used++;
    return true;
}

static void hmap_remove(hmap_t *m, void *p) {
    size_t i = hmap_slot(m, p);
    while (m->ptr[i] != NULL) {
        if (m->ptr[i] == p) {
            m->ptr[i] = HMAP_TOMB;
            return;
        }
        i = (i + 1) & (m->cap - 1);
    }
}

/* --- free lists -------------------------------------------------------- */

/* Insert p into the list for `order`, keeping ascending address order. */
static void list_insert(buddy_t *b, size_t order, void *p) {
    fnode_t *nd = malloc(sizeof *nd);
    if (!nd) abort();
    nd->p = p;
    fnode_t **lnk = &b->free_list[order];
    while (*lnk != NULL && *lnk != p && (char *)(*lnk)->p < (char *)p) lnk = &(*lnk)->next;
    if (*lnk == p) { free(nd); return; } /* already free: ignore */
    nd->next = *lnk;
    *lnk = nd;
}

/* If `p` is free at `order`, unlink it. Returns true on success. */
static bool list_remove(buddy_t *b, size_t order, void *p) {
    fnode_t **lnk = &b->free_list[order];
    while (*lnk != NULL) {
        if ((*lnk)->p == p) {
            fnode_t *dead = *lnk;
            *lnk = dead->next;
            free(dead);
            return true;
        }
        lnk = &(*lnk)->next;
    }
    return false;
}

/* --- API ---------------------------------------------------------------- */

buddy_t *buddy_init(void *arena, size_t size, size_t min_block) {
    if (!arena || !is_pow2(size) || !is_pow2(min_block) ||
        min_block < 16 || size < min_block)
        return NULL;

    buddy_t *b = calloc(1, sizeof *b);
    if (!b) return NULL;
    b->base = arena;
    b->size = size;
    b->min_block = min_block;
    b->norders = ctz_pow2(size / min_block) + 1;
    b->free_list = calloc(b->norders, sizeof *b->free_list);
    if (!b->free_list) { free(b); return NULL; }

    hmap_init(&b->alloc_map, 64);
    /* The whole arena starts as one free block at the top order. */
    list_insert(b, b->norders - 1, arena);
    return b;
}

void *buddy_alloc(buddy_t *b, size_t n) {
    if (!b || n == 0 || n > b->size) return NULL;

    /* Round n up to the next power of two >= min_block. */
    size_t sz = b->min_block;
    while (sz < n) {
        sz <<= 1;
        if (sz == 0) return NULL; /* would overflow size_t */
    }
    size_t order = ctz_pow2(sz / b->min_block);

    /* Lowest fitting order with a free block; head is the lowest address. */
    size_t o = order;
    while (o < b->norders && b->free_list[o] == NULL) o++;
    if (o == b->norders) return NULL; /* nothing fits */

    fnode_t *nd = b->free_list[o];
    void *p = nd->p;
    b->free_list[o] = nd->next;
    free(nd);

    /* Split down to the requested order: keep the lower half, free the
     * upper half back into its (smaller) order list. */
    while (o > order) {
        o--;
        size_t half = b->min_block << o;
        list_insert(b, o, (char *)p + half);
    }

    hmap_insert(&b->alloc_map, p, order);
    return p;
}

void buddy_free(buddy_t *b, void *p) {
    if (!b || !p) return;

    size_t order;
    if (!hmap_find(&b->alloc_map, p, &order)) return; /* unknown pointer */
    hmap_remove(&b->alloc_map, p);

    /* Merge with the buddy while the buddy is free at this order. The
     * merged block starts at the lower of the two halves. */
    size_t o = order;
    size_t cur = (size_t)((char *)p - b->base);
    for (;;) {
        size_t bsz = b->min_block << o;
        size_t boff = cur ^ bsz; /* blocks are naturally aligned */
        if (!list_remove(b, o, b->base + boff)) break;
        if (boff < cur) cur = boff;
        o++;
    }

    list_insert(b, o, b->base + cur);
}

size_t buddy_free_bytes(const buddy_t *b) {
    if (!b) return 0;
    size_t total = 0;
    for (size_t o = 0; o < b->norders; o++) {
        for (const fnode_t *nd = b->free_list[o]; nd; nd = nd->next)
            total += b->min_block << o;
    }
    return total;
}

size_t buddy_largest_free(const buddy_t *b) {
    if (!b) return 0;
    for (size_t o = b->norders; o-- > 0;) {
        if (b->free_list[o] != NULL) return b->min_block << o;
    }
    return 0;
}

void buddy_destroy(buddy_t *b) {
    if (!b) return;
    for (size_t o = 0; o < b->norders; o++) {
        fnode_t *nd = b->free_list[o];
        while (nd) {
            fnode_t *next = nd->next;
            free(nd);
            nd = next;
        }
    }
    free(b->free_list);
    free(b->alloc_map.ptr);
    free(b->alloc_map.order);
    free(b);
}
```
