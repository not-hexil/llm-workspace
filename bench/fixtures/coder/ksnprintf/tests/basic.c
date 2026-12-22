#include "kprintf.h"
#include "check.h"
#include <limits.h>
#include <stdio.h>
#include <string.h>

/* Compare ksnprintf with libc snprintf on the same arguments. */
#define SAME(...)                                                                  \
    do {                                                                           \
        char a[256], b[256];                                                       \
        int ra = ksnprintf(a, sizeof a, __VA_ARGS__);                              \
        int rb = snprintf(b, sizeof b, __VA_ARGS__);                               \
        if (ra != rb || strcmp(a, b) != 0) {                                       \
            fprintf(stderr, "mismatch for %s: got [%s] %d, want [%s] %d\n", #__VA_ARGS__, a, ra, b, rb); \
            CHECK(0);                                                              \
        }                                                                          \
    } while (0)

int main(void) {
    SAME("plain %% text");
    SAME("%d|%i|%u", -42, 7, 3000000000u);
    SAME("[%5d][%-5d][%05d]", 42, 42, -42);
    SAME("%x %X %#x %o %#o", 255u, 255u, 255u, 8u, 8u);
    SAME("[%s][%10s][%-10s][%.2s]", "abc", "abc", "abc", "abc");
    SAME("%c%c", 'o', 'k');
    SAME("%ld %lld %lu %zu", LONG_MIN, LLONG_MAX, ULONG_MAX, (size_t)12345);
    SAME("%p %p", (void *)0x1234abcd, (void *)0);
    char small[6];
    CHECK(ksnprintf(small, sizeof small, "%s", "truncated") == 9 && strcmp(small, "trunc") == 0);
    return 0;
}
