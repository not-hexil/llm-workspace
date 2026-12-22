#include "kprintf.h"

/* TODO: implement (no libc calls) */
int kvsnprintf(char *buf, size_t n, const char *fmt, va_list ap) {
    (void)buf; (void)n; (void)fmt; (void)ap;
    return -1;
}

int ksnprintf(char *buf, size_t n, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    int r = kvsnprintf(buf, n, fmt, ap);
    va_end(ap);
    return r;
}
