#include "buddy.h"
#include "check.h"
#include <stdint.h>
#include <stdlib.h>

#define KB 1024
static char *arena;
#define OFF(p) ((size_t)((char *)(p) - arena) / KB)

int main(void) {
    arena = aligned_alloc(4096, 64 * KB);
    buddy_t *b = buddy_init(arena, 64 * KB, 4 * KB);
    CHECK(b && buddy_free_bytes(b) == 64 * KB && buddy_largest_free(b) == 64 * KB);
    void *a = buddy_alloc(b, 5 * KB), *bb = buddy_alloc(b, 4 * KB), *c = buddy_alloc(b, 12 * KB);
    CHECK(OFF(a) == 0 && OFF(bb) == 8 && OFF(c) == 16);
    buddy_free(b, a);
    void *d = buddy_alloc(b, 8 * KB);
    buddy_free(b, bb);
    void *e = buddy_alloc(b, 20 * KB), *f = buddy_alloc(b, 16 * KB);
    CHECK(OFF(d) == 0 && OFF(e) == 32 && f == NULL);
    buddy_free(b, d); buddy_free(b, c); buddy_free(b, e);
    CHECK(buddy_free_bytes(b) == 64 * KB && buddy_largest_free(b) == 64 * KB);
    CHECK(buddy_alloc(b, 0) == NULL && buddy_alloc(b, 65 * KB) == NULL);
    buddy_destroy(b);
    free(arena);
    return 0;
}
