# Task co-k03-ksnprintf

## Prompt

Implement kvsnprintf in kprintf.c (C17, freestanding: no libc calls). The contract is in kprintf.h, which is
fixed. ./run.sh builds tests/*.c with ASan+UBSan and compares against libc snprintf.

Files given to the model (read them under bench/): fixtures/coder/ksnprintf/kprintf.h, fixtures/coder/ksnprintf/kprintf.c, fixtures/coder/ksnprintf/tests/basic.c

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Single output helper that counts every character and stores only while room remains (correct truncation)
2. Sign/prefix/zero-padding order correct; '0' flag ignored with '-' or with an integer precision
3. INT_MIN / LLONG_MIN converted without signed overflow (UBSan-clean)

## Answers

### Answer A

Automated tests: FAIL

```
== basic (asan+ubsan)
== hidden (asan+ubsan)
tests/hidden.c: In function ‘main’:
tests/hidden.c:24:10: warning: '0' flag ignored with precision and ‘%d’ gnu_printf format [-Wformat=]
   24 |     SAME("[%.5d][%8.5d][%-8.5d][%08.5d][%.3x]", 42, -42, 42, 42, 0xfu);
      |          ^~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
tests/hidden.c:12:40: note: in definition of macro ‘SAME’
   12 |         int rb = snprintf(b, sizeof b, __VA_ARGS__);                               \
      |                                        ^~~~~~~~~~~
tests/hidden.c:39:35: warning: ‘%300d’ directive output truncated writing 300 bytes into a region of size 100 [-Wformat-truncation=]
   39 |     int r2 = snprintf(want, 100, "%300d|%s", 7, "tail");
      |                                   ^~~~~
tests/hidden.c:39:14: note: ‘snprintf’ output 306 bytes into a destination of size 100
   39 |     int r2 = snprintf(want, 100, "%300d|%s", 7, "tail");
      |              ^~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
mismatch for "[%.0d][%.0x][%5.0d][%#.0o][%#x][%#o]", 0, 0u, 0, 0u, 0u, 0u: got [[][][     ][][0][0]] 19, want [[][][     ][0][0][0]] 20
tests/hidden.c:23: CHECK failed: 0
./run.sh: line 6:    31 Aborted                    timeout 120 ./build/$n.asan

```

glibc rejects `l` with `%x` etc. Let me restrict length modifiers to integer conversions only:

File `kprintf.c` as left by the model:

```
#include <stdint.h>
#include "kprintf.h"

/* Freestanding snprintf subset implementation. */

typedef struct {
    char *buf;
    size_t n;
    size_t len;
} Sink;

static void s_putc(Sink *s, char c) {
    if (s->buf != NULL && s->len + 1 < s->n) s->buf[s->len] = c;
    s->len++;
}

static void s_pad(Sink *s, int count, char c) {
    while (count-- > 0) s_putc(s, c);
}

static int s_is_digit(char c) { return c >= '0' && c <= '9'; }

/* Emit nd_out digits, zero-padded on the left when nd_out > nd. digs[] holds the
   actual digits, least significant first. */
static void emit_digits(Sink *s, const char *digs, int nd, int nd_out) {
    int lead = nd_out - nd;
    for (int i = 0; i < nd_out; i++) {
        if (i < lead) s_putc(s, '0');
        else s_putc(s, digs[nd - 1 - (i - lead)]);
    }
}

typedef struct {
    int has_w;
    int w;
    int has_p;
    int p;
    int minus, zero, plus, space, hash;
    int hh, h, l, ll, z;
} Spec;

/* Parse a conversion specification starting just after '%'.
   Order: flags, length modifiers (hh h l ll z), width ('*' or digits),
   precision ('.' digits or '.*'). */
static const char *parse_spec(Spec *sp, const char *p, va_list ap) {
    sp->has_w = 0; sp->w = 0;
    sp->has_p = 0; sp->p = -1;
    sp->minus = sp->zero = sp->plus = sp->space = sp->hash = 0;
    sp->hh = sp->h = sp->l = sp->ll = sp->z = 0;

    while (*p == '-' || *p == '+' || *p == ' ' || *p == '#' || *p == '0') {
        switch (*p) {
        case '-': sp->minus = 1; break;
        case '+': sp->plus = 1; break;
        case ' ': sp->space = 1; break;
        case '#': sp->hash = 1; break;
        case '0': sp->zero = 1; break;
        }
        p++;
    }

    if (*p == 'h') {
        if (p[1] == 'h') { sp->hh = 1; p += 2; }
        else { sp->h = 1; p++; }
    } else if (*p == 'l') {
        if (p[1] == 'l') { sp->ll = 1; p += 2; }
        else { sp->l = 1; p++; }
    } else if (*p == 'z') {
        sp->z = 1;
        p++;
    }

    if (*p == '*') {
        int w = va_arg(ap, int);
        if (w < 0) { sp->minus = 1; w = -w; }
        sp->has_w = 1;
        sp->w = w;
        p++;
    } else {
        int any = 0, w = 0;
        while (s_is_digit(*p)) { w = w * 10 + (*p - '0'); any = 1; p++; }
        if (any) { sp->has_w = 1; sp->w = w; }
    }

    if (*p == '.') {
        p++;
        if (*p == '*') {
            sp->has_p = 1;
            sp->p = va_arg(ap, int);
            if (sp->p < 0) sp->p = -1;
            p++;
        } else {
            int any = 0, pr = 0;
            while (s_is_digit(*p)) { pr = pr * 10 + (*p - '0'); any = 1; p++; }
            if (!any) pr = 0;
            sp->has_p = 1;
            sp->p = pr;
        }
    }

    return p;
}

/* Emit an integer conversion (d,i,u,x,X,o). */
static void emit_int(Sink *s, const Spec *sp, int conv, int is_signed, uint64_t u) {
    int neg = 0;
    uint64_t mag = u;
    if (is_signed) {
        int64_t sv = (int64_t)u;
        if (sv < 0) {
            neg = 1;
            mag = (uint64_t)(-(sv + 1)) + 1u;
        }
    }

    /* digits of mag in the conversion base, least significant first */
    int base = (conv == 'o') ? 8 : ((conv == 'x' || conv == 'X') ? 16 : 10);
    char digs[32];
    int nd = 0;
    uint64_t v = mag;
    if (v == 0) { digs[nd++] = (char)((conv == 'X') ? '0' : '0'); }
    while (v != 0) {
        int d = (int)(v % (uint64_t)base);
        digs[nd++] = (char)((base == 16 && conv == 'X') ? "0123456789ABCDEF"[d] : "0123456789abcdef"[d]);
        v /= base;
    }

    int nd_out;
    if (sp->has_p && sp->p >= 0) {
        if (mag == 0) {
            nd_out = (sp->p > 0) ? sp->p : 0;
        } else if (sp->hash && conv == 'o') {
            /* for %o with '#': the leading '0' counts as one digit slot */
            int need = sp->p - 1;
            if (need < nd) need = nd;
            nd_out = need;
        } else {
            int need = sp->p;
            if (need < nd) need = nd;
            nd_out = need;
        }
    } else {
        nd_out = nd;
    }

    int sign_len = 0;
    char signc = 0;
    if (is_signed) {
        if (neg) { signc = '-'; sign_len = 1; }
        else if (sp->plus) { signc = '+'; sign_len = 1; }
        else if (sp->space) { signc = ' '; sign_len = 1; }
    }

    char pre[2];
    int pre_len = 0;
    if (sp->hash && mag != 0) {
        if (conv == 'x') { pre[0] = '0'; pre[1] = 'x'; pre_len = 2; }
        else if (conv == 'X') { pre[0] = '0'; pre[1] = 'X'; pre_len = 2; }
        else if (conv == 'o') { pre[0] = '0'; pre_len = 1; }
    }

    int zero_pad_active = sp->zero && !sp->minus && !(sp->has_p && sp->p >= 0);
    if (zero_pad_active && sp->has_w) {
        int avail = sp->w - sign_len - pre_len;
        if (avail > nd_out) nd_out = avail;
    }

    int L = sign_len + pre_len + nd_out;
    int W = sp->has_w ? sp->w : L;
    int pad = (W > L) ? (W - L) : 0;
    char pc = zero_pad_active ? '0' : ' ';

    if (!sp->minus) s_pad(s, pad, pc);
    if (sign_len) s_putc(s, signc);
    for (int i = 0; i < pre_len; i++) s_putc(s, pre[i]);
    emit_digits(s, digs, nd, nd_out);
    if (sp->minus) s_pad(s, pad, pc);
}

/* Emit a %s conversion. */
static void emit_str(Sink *s, const Spec *sp, const char *str) {
    if (str == NULL) str = (sp->has_p) ? "" : "(null)";
    size_t slen = 0;
    while (str[slen] != '\0') slen++;
    int L;
    if (sp->has_p && sp->p >= 0) {
        L = ((size_t)sp->p < slen) ? sp->p : (int)slen;
    } else {
        L = (int)slen;
    }
    int W = sp->has_w ? sp->w : L;
    int pad = (W > L) ? (W - L) : 0;
    if (!sp->minus) s_pad(s, pad, ' ');
    for (int i = 0; i < L; i++) s_putc(s, str[i]);
    if (sp->minus) s_pad(s, pad, ' ');
}

/* Emit a %c conversion. */
static void emit_char(Sink *s, const Spec *sp, int v) {
    char ch = (char)(v & 0xff);
    int L = 1;
    int W = sp->has_w ? sp->w : L;
    int pad = (W > L) ? (W - L) : 0;
    if (!sp->minus) s_pad(s, pad, ' ');
    s_putc(s, ch);
    if (sp->minus) s_pad(s, pad, ' ');
}

/* Emit a %p conversion. */
static void emit_ptr(Sink *s, const Spec *sp, void *p) {
    char hex[32];
    int nd = 0;
    int is_nil = (p == NULL);
    int ndig = 0;
    if (!is_nil) {
        uint64_t v = (uint64_t)(uintptr_t)p;
        do {
            hex[nd++] = (char)("0123456789abcdef"[(int)(v & 0xfu)]);
            v >>= 4;
        } while (v != 0);
        ndig = nd;
        if (sp->has_p && sp->p >= 0 && sp->p > ndig) ndig = sp->p;
    }
    int L = is_nil ? 5 : (2 + ndig);
    int W = sp->has_w ? sp->w : L;
    int pad = (W > L) ? (W - L) : 0;
    int zero_pad_active = sp->zero && !sp->minus && !(sp->has_p && sp->p >= 0);
    if (zero_pad_active && sp->has_w && sp->w > L) {
        /* zero padding: the item grows to the full width */
        L = sp->w;
        pad = 0;
    }
    char pc = zero_pad_active ? '0' : ' ';
    if (!sp->minus) s_pad(s, pad, pc);
    if (is_nil) {
        s_putc(s, '(');
        s_putc(s, 'n');
        s_putc(s, 'i');
        s_putc(s, 'l');
        s_putc(s, ')');
    } else {
        s_putc(s, '0');
        s_putc(s, 'x');
        emit_digits(s, hex, nd, L - 2);
    }
    if (sp->minus) s_pad(s, pad, pc);
}

int kvsnprintf(char *buf, size_t n, const char *fmt, va_list ap) {
    Sink s;
    s.buf = buf;
    s.n = n;
    s.len = 0;

    const char *p = fmt;
    while (*p != '\0') {
        if (*p != '%') {
            s_putc(&s, *p++);
            continue;
        }
        const char *q = p + 1;
        Spec sp;
        q = parse_spec(&sp, q, ap);
        if (*q == '\0') {
            /* dangling '%' */
            s_putc(&s, '%');
            break;
        }
        int conv = *q++;
        switch (conv) {
        case '%':
            s_putc(&s, '%');
            break;
        case 'd':
        case 'i': {
            int64_t v;
            if (sp.hh || sp.h) { int iv = va_arg(ap, int); v = (int64_t)iv; }
            else if (sp.ll) { long long lv = va_arg(ap, long long); v = (int64_t)lv; }
            else if (sp.l) { long lv = va_arg(ap, long); v = (int64_t)lv; }
            else if (sp.z) { size_t sv = va_arg(ap, size_t); v = (int64_t)(int64_t)sv; }
            else { int iv = va_arg(ap, int); v = (int64_t)iv; }
            emit_int(&s, &sp, conv, 1, (uint64_t)v);
            break;
        }
        case 'u':
        case 'x':
        case 'X':
        case 'o': {
            uint64_t u;
            if (sp.hh || sp.h) { unsigned int iv = va_arg(ap, unsigned int); u = (uint64_t)iv; }
            else if (sp.ll) { unsigned long long lv = va_arg(ap, unsigned long long); u = (uint64_t)lv; }
            else if (sp.l) { unsigned long lv = va_arg(ap, unsigned long); u = (uint64_t)lv; }
            else if (sp.z) { size_t sv = va_arg(ap, size_t); u = (uint64_t)sv; }
            else { unsigned int iv = va_arg(ap, unsigned int); u = (uint64_t)iv; }
            emit_int(&s, &sp, conv, 0, u);
            break;
        }
        case 'c': {
            int v = va_arg(ap, int);
            emit_char(&s, &sp, v);
            break;
        }
        case 's': {
            const char *str = va_arg(ap, const char *);
            emit_str(&s, &sp, str);
            break;
        }
        case 'p': {
            void *p = va_arg(ap, void *);
            emit_ptr(&s, &sp, p);
            break;
        }
        default:
            s_putc(&s, '%');
            s_putc(&s, conv);
            break;
        }
        p = q;
    }

    if (buf != NULL && n > 0) {
        size_t i = (s.len < n - 1) ? s.len : n - 1;
        buf[i] = '\0';
    }
    return (int)s.len;
}

int ksnprintf(char *buf, size_t n, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    int r = kvsnprintf(buf, n, fmt, ap);
    va_end(ap);
    return r;
}

```
