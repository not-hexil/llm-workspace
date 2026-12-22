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

Implemented the buddy allocator in `buddy.c`.

- Uses malloc’d bookkeeping only: per-order free bitsets plus a hash table for allocated block sizes.
- Implements smallest-order/lowest-address allocation, splitting, buddy coalescing, free-byte and largest-free tracking.
- Validates init arguments and handles `NULL`/invalid inputs defensively.
- Made `run.sh` default `SRC=buddy.c` so `./run.sh` works directly.

Tests pass:
- `./run.sh` → PASS with ASan+UBSan
- `TSAN=1 ./run.sh` → PASS

File `buddy.c` as left by the model:

```
#include "buddy.h"

#include <stdint.h>
#include <stdlib.h>

typedef struct alloc_node {
    size_t unit;
    unsigned order;
    struct alloc_node *next;
} alloc_node_t;

struct buddy {
    void *arena;
    size_t size;
    size_t min_block;

    unsigned u;          /* order of a whole arena; block size = min_block << order */
    size_t n_orders;

    uint64_t **bits;     /* one bitset per order: bit set => block is free */
    size_t *words;       /* words in each bitset */
    size_t *counts;      /* number of free blocks per order */
    int largest_order;   /* highest order with a free block, or -1 */
    size_t free_bytes;

    alloc_node_t **alloc_buckets;
    size_t alloc_cap;
    size_t alloc_count;
};

static int is_pow2(size_t x) {
    return x != 0 && (x & (x - 1)) == 0;
}

static unsigned ctz64(uint64_t x) {
    unsigned n = 0;
    while ((x & 1ULL) == 0) {
        x >>= 1;
        n++;
    }
    return n;
}

static size_t block_size(const buddy_t *b, unsigned o) {
    return b->min_block << o;
}

static int free_get(const buddy_t *b, unsigned o, size_t idx) {
    uint64_t w = b->bits[o][idx >> 6];
    return (int)((w >> (idx & 63)) & 1ULL);
}

static void free_set(buddy_t *b, unsigned o, size_t idx) {
    b->bits[o][idx >> 6] |= 1ULL << (idx & 63);
    b->counts[o]++;
    b->free_bytes += block_size(b, o);
    if ((int)o > b->largest_order) b->largest_order = (int)o;
}

static void free_clear(buddy_t *b, unsigned o, size_t idx) {
    b->bits[o][idx >> 6] &= ~(1ULL << (idx & 63));
    b->counts[o]--;
    b->free_bytes -= block_size(b, o);
    if ((int)o == b->largest_order && b->counts[o] == 0) {
        while (b->largest_order >= 0 && b->counts[(size_t)b->largest_order] == 0) {
            b->largest_order--;
        }
    }
}

static size_t lowest_free_index(const buddy_t *b, unsigned o) {
    const uint64_t *bits = b->bits[o];
    for (size_t w = 0; w < b->words[o]; w++) {
        if (bits[w] != 0) {
            return w * 64 + ctz64(bits[w]);
        }
    }
    return (size_t)-1;
}

static size_t hash_unit(size_t x, size_t cap) {
    x ^= x >> 33;
    x *= 0xff51afd7ed558ccdULL;
    x ^= x >> 33;
    x *= 0xc4ceb9fe1a85ec53ULL;
    x ^= x >> 33;
    return x & (cap - 1);
}

static int alloc_grow(buddy_t *b) {
    size_t ncap = b->alloc_cap ? b->alloc_cap * 2 : 16;
    alloc_node_t **nb = calloc(ncap, sizeof(*nb));
    if (!nb) return 0;

    for (size_t i = 0; i < b->alloc_cap; i++) {
        alloc_node_t *node = b->alloc_buckets[i];
        while (node) {
            alloc_node_t *next = node->next;
            size_t h = hash_unit(node->unit, ncap);
            node->next = nb[h];
            nb[h] = node;
            node = next;
        }
    }

    free(b->alloc_buckets);
    b->alloc_buckets = nb;
    b->alloc_cap = ncap;
    return 1;
}

static int alloc_insert(buddy_t *b, size_t unit, unsigned order) {
    if ((b->alloc_count + 1) * 4 > b->alloc_cap * 3) {
        if (!alloc_grow(b)) return 0;
    }

    size_t h = hash_unit(unit, b->alloc_cap);
    for (alloc_node_t *node = b->alloc_buckets[h]; node; node = node->next) {
        if (node->unit == unit) {
            node->order = order;
            return 1;
        }
    }

    alloc_node_t *node = malloc(sizeof(*node));
    if (!node) return 0;
    node->unit = unit;
    node->order = order;
    node->next = b->alloc_buckets[h];
    b->alloc_buckets[h] = node;
    b->alloc_count++;
    return 1;
}

static alloc_node_t *alloc_lookup(buddy_t *b, size_t unit) {
    if (!b->alloc_buckets) return NULL;
    size_t h = hash_unit(unit, b->alloc_cap);
    for (alloc_node_t *node = b->alloc_buckets[h]; node; node = node->next) {
        if (node->unit == unit) return node;
    }
    return NULL;
}

static void alloc_remove_node(buddy_t *b, alloc_node_t *target) {
    if (!target) return;
    size_t h = hash_unit(target->unit, b->alloc_cap);
    alloc_node_t **pp = &b->alloc_buckets[h];
    while (*pp && *pp != target) pp = &(*pp)->next;
    if (*pp == target) {
        *pp = target->next;
        free(target);
        b->alloc_count--;
    }
}

static void destroy_parts(buddy_t *b) {
    if (!b) return;
    if (b->bits) {
        for (size_t o = 0; o < b->n_orders; o++) free(b->bits[o]);
        free(b->bits);
    }
    free(b->words);
    free(b->counts);
    if (b->alloc_buckets) {
        for (size_t i = 0; i < b->alloc_cap; i++) {
            alloc_node_t *node = b->alloc_buckets[i];
            while (node) {
                alloc_node_t *next = node->next;
                free(node);
                node = next;
            }
        }
        free(b->alloc_buckets);
    }
    free(b);
}

buddy_t *buddy_init(void *arena, size_t size, size_t min_block) {
    if (!arena || !is_pow2(size) || !is_pow2(min_block)) return NULL;
    if (min_block < 16 || size < min_block) return NULL;

    buddy_t *b = calloc(1, sizeof(*b));
    if (!b) return NULL;

    b->arena = arena;
    b->size = size;
    b->min_block = min_block;

    size_t ratio = size / min_block;
    unsigned u = 0;
    while (ratio > 1) {
        ratio >>= 1;
        u++;
    }
    b->u = u;
    b->n_orders = (size_t)u + 1;

    b->bits = calloc(b->n_orders, sizeof(*b->bits));
    b->words = calloc(b->n_orders, sizeof(*b->words));
    b->counts = calloc(b->n_orders, sizeof(*b->counts));
    if (!b->bits || !b->words || !b->counts) {
        destroy_parts(b);
        return NULL;
    }

    for (unsigned o = 0; o <= u; o++) {
        size_t num = (size_t)1 << (u - o);
        size_t w = (num + 63) / 64;
        b->words[o] = w;
        b->bits[o] = calloc(w, sizeof(*b->bits[o]));
        if (!b->bits[o]) {
            destroy_parts(b);
            return NULL;
        }
    }

    b->bits[u][0] |= 1ULL;
    b->counts[u] = 1;
    b->largest_order = (int)u;
    b->free_bytes = size;

    b->alloc_cap = 16;
    b->alloc_buckets = calloc(b->alloc_cap, sizeof(*b->alloc_buckets));
    if (!b->alloc_buckets) {
        destroy_parts(b);
        return NULL;
    }

    return b;
}

void *buddy_alloc(buddy_t *b, size_t n) {
    if (!b || n == 0 || n > b->size) return NULL;

    size_t block = b->min_block;
    unsigned target = 0;
    while (block < n) {
        if (block > SIZE_MAX / 2) return NULL;
        block <<= 1;
        target++;
        if (target > b->u) return NULL;
    }

    unsigned chosen = 0;
    size_t chosen_idx = 0;
    int found = 0;
    for (unsigned o = target; o <= b->u; o++) {
        if (b->counts[o] != 0) {
            size_t idx = lowest_free_index(b, o);
            if (idx != (size_t)-1) {
                chosen = o;
                chosen_idx = idx;
                found = 1;
                break;
            }
        }
    }
    if (!found) return NULL;

    size_t unit = (size_t)chosen_idx << chosen;
    if (!alloc_insert(b, unit, target)) return NULL;

    void *p = (char *)b->arena + unit * b->min_block;

    free_clear(b, chosen, chosen_idx);
    unsigned o = chosen;
    size_t idx = chosen_idx;
    while (o > target) {
        o--;
        size_t upper = (idx << 1) | 1;
        free_set(b, o, upper);
        idx <<= 1;
    }

    return p;
}

void buddy_free(buddy_t *b, void *p) {
    if (!b || !p) return;

    uintptr_t base = (uintptr_t)b->arena;
    uintptr_t addr = (uintptr_t)p;
    if (addr < base) return;
    size_t off = (size_t)(addr - base);
    if (off >= b->size || off % b->min_block != 0) return;

    size_t unit = off / b->min_block;
    alloc_node_t *node = alloc_lookup(b, unit);
    if (!node) return;
    unsigned t = node->order;
    alloc_remove_node(b, node);

    size_t idx = unit >> t;
    while (t < b->u) {
        size_t buddy = idx ^ 1;
        if (!free_get(b, t, buddy)) break;
        free_clear(b, t, buddy);
        t++;
        idx >>= 1;
    }
    free_set(b, t, idx);
}

size_t buddy_free_bytes(const buddy_t *b) {
    if (!b) return 0;
    return b->free_bytes;
}

size_t buddy_largest_free(const buddy_t *b) {
    if (!b || b->largest_order < 0) return 0;
    return block_size(b, (unsigned)b->largest_order);
}

void buddy_destroy(buddy_t *b) {
    destroy_parts(b);
}

```
