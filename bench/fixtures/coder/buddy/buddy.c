#include "buddy.h"

/* TODO: implement */
buddy_t *buddy_init(void *arena, size_t size, size_t min_block) {
    (void)arena; (void)size; (void)min_block;
    return NULL;
}
void *buddy_alloc(buddy_t *b, size_t n) { (void)b; (void)n; return NULL; }
void buddy_free(buddy_t *b, void *p) { (void)b; (void)p; }
size_t buddy_free_bytes(const buddy_t *b) { (void)b; return 0; }
size_t buddy_largest_free(const buddy_t *b) { (void)b; return 0; }
void buddy_destroy(buddy_t *b) { (void)b; }
