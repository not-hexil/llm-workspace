#include "buddy.h"
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

struct buddy {
    char *base;
    size_t size, min;
    int orders;              /* order k: block size min << k, k in [0, orders) */
    unsigned char *state;    /* per min-block: order+1 if a FREE block of that order starts here, 0 otherwise */
    unsigned char *alloc;    /* per min-block: order+1 if an ALLOCATED block starts here */
};

static int is_pow2(size_t x) { return x && !(x & (x - 1)); }

buddy_t *buddy_init(void *arena, size_t size, size_t min_block) {
    if (!arena || !is_pow2(size) || !is_pow2(min_block) || min_block < 16 || size < min_block) return NULL;
    buddy_t *b = calloc(1, sizeof *b);
    size_t n = size / min_block;
    b->base = arena; b->size = size; b->min = min_block;
    while ((min_block << b->orders) <= size) b->orders++;
    b->state = calloc(n, 1);
    b->alloc = calloc(n, 1);
    b->state[0] = (unsigned char)b->orders;   /* one free block of the top order */
    return b;
}

void *buddy_alloc(buddy_t *b, size_t n) {
    if (!n || n > b->size) return NULL;
    int want = 0;
    while ((b->min << want) < n) want++;
    size_t nb = b->size / b->min;
    for (int k = want; k < b->orders; k++) {
        size_t step = (size_t)1 << k;
        for (size_t i = 0; i < nb; i += step) {
            if (b->state[i] != k + 1) continue;
            b->state[i] = 0;
            while (k > want) {             /* split: keep lower half */
                k--;
                b->state[i + ((size_t)1 << k)] = (unsigned char)(k + 1);
            }
            b->alloc[i] = (unsigned char)(want + 1);
            return b->base + i * b->min;
        }
    }
    return NULL;
}

void buddy_free(buddy_t *b, void *p) {
    if (!p) return;
    size_t i = (size_t)((char *)p - b->base) / b->min;
    int k = b->alloc[i] - 1;
    b->alloc[i] = 0;
    while (k + 1 < b->orders) {
        size_t buddy = i ^ ((size_t)1 << k);
        if (b->state[buddy] != k + 1) break;
        b->state[buddy] = 0;
        i &= ~((size_t)1 << k);
        k++;
    }
    b->state[i] = (unsigned char)(k + 1);
}

size_t buddy_free_bytes(const buddy_t *b) {
    size_t t = 0, nb = b->size / b->min;
    for (size_t i = 0; i < nb; i++) if (b->state[i]) t += b->min << (b->state[i] - 1);
    return t;
}

size_t buddy_largest_free(const buddy_t *b) {
    size_t best = 0, nb = b->size / b->min;
    for (size_t i = 0; i < nb; i++)
        if (b->state[i] && (b->min << (b->state[i] - 1)) > best) best = b->min << (b->state[i] - 1);
    return best;
}

void buddy_destroy(buddy_t *b) {
    if (!b) return;
    free(b->state);
    free(b->alloc);
    free(b);
}
