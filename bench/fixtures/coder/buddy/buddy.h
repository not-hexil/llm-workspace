/* Buddy allocator over a caller-provided arena (C17). FIXED header: implement buddy.c.
 *
 * Contract:
 * - buddy_init(arena, size, min_block): `size` and `min_block` are powers of two, min_block >= 16,
 *   size >= min_block, `arena` aligned to `size` is NOT guaranteed (offsets are relative to arena).
 *   Returns NULL on invalid arguments. Bookkeeping may be malloc'd; it must not live in the arena.
 * - buddy_alloc(b, n): rounds n up to the next power of two >= min_block and returns a block of that
 *   size. Policy: take the LOWEST-ADDRESS free block of the smallest order that fits; when splitting,
 *   keep the lower half and free the upper half. Returns NULL if n == 0 or nothing fits.
 * - buddy_free(b, p): p came from buddy_alloc (NULL is a no-op). Merges with the buddy repeatedly while
 *   the buddy is entirely free. The allocator must know each block's size from p alone.
 * - buddy_free_bytes: total free bytes. buddy_largest_free: size of the largest free block (0 if none).
 * - O(log(size/min_block)) per operation apart from the lowest-address search, which may be O(free
 *   blocks of that order).
 */
#pragma once
#include <stddef.h>

typedef struct buddy buddy_t;

buddy_t *buddy_init(void *arena, size_t size, size_t min_block);
void *buddy_alloc(buddy_t *b, size_t n);
void buddy_free(buddy_t *b, void *p);
size_t buddy_free_bytes(const buddy_t *b);
size_t buddy_largest_free(const buddy_t *b);
void buddy_destroy(buddy_t *b);
