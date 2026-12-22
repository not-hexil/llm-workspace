#include "kprintf.h"
#include "check.h"
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define SAME(...)                                                                  \
    do {                                                                           \
        char a[512], b[512];                                                       \
        int ra = ksnprintf(a, sizeof a, __VA_ARGS__);                              \
        int rb = snprintf(b, sizeof b, __VA_ARGS__);                               \
        if (ra != rb || strcmp(a, b) != 0) {                                       \
            fprintf(stderr, "mismatch for %s: got [%s] %d, want [%s] %d\n", #__VA_ARGS__, a, ra, b, rb); \
            CHECK(0);                                                              \
        }                                                                          \
    } while (0)

int main(void) {
    SAME("%d %d", INT_MIN, INT_MAX);
    SAME("%lld %lld", LLONG_MIN, -1LL);
    SAME("[%+d][% d][%+d][% 5d][%+05d]", 5, 5, -5, 5, 5);
    SAME("[%.0d][%.0x][%5.0d][%#.0o][%#x][%#o]", 0, 0u, 0, 0u, 0u, 0u);
    SAME("[%.5d][%8.5d][%-8.5d][%08.5d][%.3x]", 42, -42, 42, 42, 0xfu);
    SAME("[%*d][%-*d][%*d][%.*d][%.*s]", 6, 1, 6, 1, -6, 1, 4, 7, 2, "hello");
    SAME("[%.*d][%.*s]", -1, 7, -3, "xyz");
    SAME("[%hhd][%hhu][%hd][%hu]", 300, 300, 70000, 70000);
    SAME("[%#X][%#10x][%-#10x][%#010x]", 0xabcu, 0xabcu, 0xabcu, 0xabcu);
    SAME("[%llx][%llo][%zx]", 0xffffffffffffffffULL, 01777ULL, (size_t)SIZE_MAX);
    SAME("[%5c][%-3c]", 'x', 'y');
    SAME("[%20p][%-20p]", (void *)0xdeadbeef, (void *)0xdeadbeef);
    /* truncation and NULL buffer */
    CHECK(ksnprintf(NULL, 0, "%d-%s", 12345, "abcdef") == 12);
    char t[4] = "zzz";
    CHECK(ksnprintf(t, 1, "%d", 99) == 2 && t[0] == '\0' && t[1] == 'z');
    char big[600];
    char want[600];
    int r1 = ksnprintf(big, 100, "%300d|%s", 7, "tail");
    int r2 = snprintf(want, 100, "%300d|%s", 7, "tail");
    CHECK(r1 == r2 && strcmp(big, want) == 0);
    return 0;
}
