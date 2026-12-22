#include "kprintf.h"
#include <stdint.h>

typedef struct {
    char *buf;
    size_t n, len;
} out_t;

static void put(out_t *o, char c) {
    if (o->n && o->len < o->n - 1) o->buf[o->len] = c;
    o->len++;
}
static void pad(out_t *o, char c, int k) {
    while (k-- > 0) put(o, c);
}
static size_t slen(const char *s, int maxlen) {
    size_t k = 0;
    while ((maxlen < 0 || k < (size_t)maxlen) && s[k]) k++;
    return k;
}

int kvsnprintf(char *buf, size_t n, const char *fmt, va_list ap) {
    out_t o = {buf, n, 0};
    for (const char *f = fmt; *f; f++) {
        if (*f != '%') { put(&o, *f); continue; }
        f++;
        int left = 0, zero = 0, plus = 0, space = 0, alt = 0, width = 0, prec = -1;
        for (;; f++) {
            if (*f == '-') left = 1;
            else if (*f == '0') zero = 1;
            else if (*f == '+') plus = 1;
            else if (*f == ' ') space = 1;
            else if (*f == '#') alt = 1;
            else break;
        }
        if (*f == '*') {
            width = va_arg(ap, int);
            if (width < 0) { left = 1; width = -width; }
            f++;
        } else {
            while (*f >= '0' && *f <= '9') width = width * 10 + (*f++ - '0');
        }
        if (*f == '.') {
            f++;
            if (*f == '*') { prec = va_arg(ap, int); if (prec < 0) prec = -1; f++; }
            else { prec = 0; while (*f >= '0' && *f <= '9') prec = prec * 10 + (*f++ - '0'); }
        }
        int lm = 0; /* -2 hh, -1 h, 0 int, 1 l, 2 ll, 3 z */
        if (*f == 'h') { lm = -1; f++; if (*f == 'h') { lm = -2; f++; } }
        else if (*f == 'l') { lm = 1; f++; if (*f == 'l') { lm = 2; f++; } }
        else if (*f == 'z') { lm = 3; f++; }
        char c = *f;
        if (!c) break;
        if (c == '%') {
            if (!left) pad(&o, ' ', width - 1);
            put(&o, '%');
            if (left) pad(&o, ' ', width - 1);
            continue;
        }
        if (c == 'c') {
            char ch = (char)va_arg(ap, int);
            if (!left) pad(&o, ' ', width - 1);
            put(&o, ch);
            if (left) pad(&o, ' ', width - 1);
            continue;
        }
        if (c == 's') {
            const char *s = va_arg(ap, const char *);
            if (!s) s = "(null)";
            int k = (int)slen(s, prec);
            if (!left) pad(&o, ' ', width - k);
            for (int i = 0; i < k; i++) put(&o, s[i]);
            if (left) pad(&o, ' ', width - k);
            continue;
        }
        uint64_t v = 0;
        int neg = 0, base = 10, upper = 0;
        const char *prefix = "";
        if (c == 'p') {
            void *p = va_arg(ap, void *);
            if (!p) {
                const char *s = "(nil)";
                if (!left) pad(&o, ' ', width - 5);
                for (int i = 0; i < 5; i++) put(&o, s[i]);
                if (left) pad(&o, ' ', width - 5);
                continue;
            }
            v = (uintptr_t)p; base = 16; prefix = "0x"; prec = -1; zero = 0; plus = space = 0;
        } else if (c == 'd' || c == 'i') {
            int64_t sv;
            switch (lm) {
            case -2: sv = (signed char)va_arg(ap, int); break;
            case -1: sv = (short)va_arg(ap, int); break;
            case 1: sv = va_arg(ap, long); break;
            case 2: sv = va_arg(ap, long long); break;
            case 3: sv = (int64_t)va_arg(ap, size_t); break;
            default: sv = va_arg(ap, int);
            }
            neg = sv < 0;
            v = neg ? (uint64_t)0 - (uint64_t)sv : (uint64_t)sv;
        } else if (c == 'u' || c == 'x' || c == 'X' || c == 'o') {
            switch (lm) {
            case -2: v = (unsigned char)va_arg(ap, unsigned); break;
            case -1: v = (unsigned short)va_arg(ap, unsigned); break;
            case 1: v = va_arg(ap, unsigned long); break;
            case 2: v = va_arg(ap, unsigned long long); break;
            case 3: v = va_arg(ap, size_t); break;
            default: v = va_arg(ap, unsigned);
            }
            if (c == 'x' || c == 'X') { base = 16; upper = c == 'X'; if (alt && v) prefix = upper ? "0X" : "0x"; }
            if (c == 'o') base = 8;
            plus = space = 0;
        } else {
            put(&o, '%');
            put(&o, c);
            continue;
        }
        char digits[32];
        int nd = 0;
        const char *dig = upper ? "0123456789ABCDEF" : "0123456789abcdef";
        while (v) { digits[nd++] = dig[v % (uint64_t)base]; v /= (uint64_t)base; }
        if (nd == 0 && prec != 0) digits[nd++] = '0';
        int zeros = prec > nd ? prec - nd : 0;
        if (c == 'o' && alt && (nd == 0 || digits[nd - 1] != '0') && zeros == 0) zeros = 1;
        char sign = neg ? '-' : plus ? '+' : space ? ' ' : 0;
        int plen = (int)slen(prefix, -1);
        int total = (sign ? 1 : 0) + plen + zeros + nd;
        int zpad = (zero && !left && prec < 0) ? width - total : 0;
        if (!left && !zpad) pad(&o, ' ', width - total);
        if (sign) put(&o, sign);
        for (int i = 0; i < plen; i++) put(&o, prefix[i]);
        pad(&o, '0', zpad + zeros);
        while (nd) put(&o, digits[--nd]);
        if (left) pad(&o, ' ', width - total);
    }
    if (n) buf[o.len < n ? o.len : n - 1] = '\0';
    return (int)o.len;
}

int ksnprintf(char *buf, size_t n, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    int r = kvsnprintf(buf, n, fmt, ap);
    va_end(ap);
    return r;
}
