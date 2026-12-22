#include "buddy.h"
#include "check.h"
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define SIZE (1u << 20)
#define MIN 64u

static uint64_t s = 1;
static uint64_t rnd(void) { s = s * 6364136223846793005ULL + 1442695040888963407ULL; return s >> 33; }
static size_t round_up(size_t n) { size_t r = MIN; while (r < n) r <<= 1; return r; }

int main(void) {
    static char small[1000];
    CHECK(buddy_init(small, 1000, 16) == NULL);  /* not a power of two */
    CHECK(buddy_init(small, 512, 8) == NULL);    /* min_block < 16 */
    char *arena = malloc(SIZE + 1);                        /* deliberately not aligned to SIZE */
    char *base = arena + 1;
    buddy_t *b = buddy_init(base, SIZE, MIN);
    CHECK(b);
    enum { N = 2000 };
    void *ptr[N] = {0};
    size_t sz[N] = {0};
    size_t used = 0;
    for (int step = 0; step < 300000; step++) {
        int i = (int)(rnd() % N);
        if (ptr[i]) {
            CHECK((unsigned char)((char *)ptr[i])[0] == (unsigned char)i && (unsigned char)((char *)ptr[i])[sz[i] - 1] == (unsigned char)i);
            buddy_free(b, ptr[i]);
            used -= round_up(sz[i]);
            ptr[i] = NULL;
        } else {
            size_t n = 1 + rnd() % (rnd() % 8 == 0 ? 65536 : 2048);
            void *p = buddy_alloc(b, n);
            if (p) {
                size_t r = round_up(n);
                size_t off = (size_t)((char *)p - base);
                CHECK(off % r == 0 && off + r <= SIZE);
                memset(p, i, n);
                ptr[i] = p; sz[i] = n; used += r;
            }
        }
        CHECK(buddy_free_bytes(b) == SIZE - used);
    }
    for (int i = 0; i < N; i++) if (ptr[i]) buddy_free(b, ptr[i]);
    CHECK(buddy_free_bytes(b) == SIZE && buddy_largest_free(b) == SIZE);
    /* lowest-address policy after fragmentation */
    void *x[16];
    for (int i = 0; i < 16; i++) x[i] = buddy_alloc(b, SIZE / 16);
    buddy_free(b, x[9]); buddy_free(b, x[3]); buddy_free(b, x[12]);
    CHECK(buddy_alloc(b, 1) == (char *)base + 3 * (SIZE / 16));
    CHECK(buddy_largest_free(b) == SIZE / 16);
    buddy_destroy(b);
    free(arena);
    return 0;
}
