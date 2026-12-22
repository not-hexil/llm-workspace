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

Automated tests: PASS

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
PASS

```

Implemented `kvsnprintf` in `/work/kprintf.c` as a freestanding, libc-free `snprintf` equivalent.

Supports:
- Conversions: `%d %i %u %x %X %o %c %s %p %%`
- Flags: `-`, `0`, `+`, ` `, `#`
- Width/precision via decimal digits or `*`
- Length modifiers: `hh`, `h`, `l`, `ll`, `z`
- glibc-style `%p` (`0x…`, `(nil)`)
- Correct `snprintf` truncation, NUL-termination, and would-be-length return semantics

Verification:
- `SRC=kprintf.c ./run.sh` → `PASS`
- `SRC=kprintf.c TSAN=1 ./run.sh` → `PASS`

File `kprintf.c` as left by the model:

```
 avail ? count : avail;
        for (size_t i = 0; i < wr; i++) {
            o->buf[o->wpos + i] = c;
        }
        o->wpos += wr;
    }
}

static void emit_str(struct out *o, const char *s, size_t count)
{
    for (size_t i = 0; i < count; i++) {
        emit_char(o, s[i]);
    }
}

static size_t kstrlen(const char *s)
{
    size_t n = 0;
    while (s[n] != '\0') {
        n++;
    }
    return n;
}

static char hex_digit(unsigned d, int upper)
{
    if (d < 10u) {
        return (char)('0' + d);
    }
    return (char)((upper ? 'A' : 'a') + (d - 10u));
}

static intmax_t get_signed(va_list ap, int len)
{
    switch (len) {
    case LEN_HH: {
        int v = va_arg(ap, int);
        return (signed char)v;
    }
    case LEN_H: {
        int v = va_arg(ap, int);
        return (short)v;
    }
    case LEN_L:
        return va_arg(ap, long);
    case LEN_LL:
        return va_arg(ap, long long);
    case LEN_Z:
        return va_arg(ap, ptrdiff_t);
    default:
        return va_arg(ap, int);
    }
}

static uintmax_t get_unsigned(va_list ap, int len)
{
    switch (len) {
    case LEN_HH: {
        int v = va_arg(ap, int);
        return (unsigned char)v;
    }
    case LEN_H: {
        int v = va_arg(ap, int);
        return (unsigned short)v;
    }
    case LEN_L:
        return va_arg(ap, unsigned long);
    case LEN_LL:
        return va_arg(ap, unsigned long long);
    case LEN_Z:
        return va_arg(ap, size_t);
    default:
        return va_arg(ap, unsigned int);
    }
}

static uintmax_t magnitude(intmax_t v)
{
    if (v < 0) {
        /* Avoid negating the most negative value directly. */
        return (uintmax_t)(-(v + 1)) + 1u;
    }
    return (uintmax_t)v;
}

static void emit_digits_padded(struct out *o, const char *digits, size_t nd, size_t min_digits)
{
    if (min_digits > nd) {
        emit_repeat(o, '0', min_digits - nd);
    }
    for (size_t i = nd; i > 0; i--) {
        emit_char(o, digits[i - 1]);
    }
}

static void emit_integer(struct out *o, uintmax_t mag, int neg, int is_signed,
                         int base, int upper, struct spec f)
{
    char digits[64];
    size_t nd = 0;
    uintmax_t m = mag;

    do {
        unsigned d = (unsigned)(m % (uintmax_t)base);
        digits[nd++] = (base == 16) ? hex_digit(d, upper) : (char)('0' + d);
        m /= (uintmax_t)base;
    } while (m != 0);

    char sign = 0;
    if (is_signed) {
        if (neg) {
            sign = '-';
        } else if (f.plus) {
            sign = '+';
        } else if (f.space) {
            sign = ' ';
        }
    }

    size_t sign_len = sign ? 1u : 0u;
    size_t prefix_len = 0;
    char prefix0 = 0;
    char prefix1 = 0;
    size_t min_digits = nd;
    int suppress_digits = 0;

    if (base == 8 && f.hash) {
        /* For octal, '#' forces a leading zero by increasing the minimum
         * number of digits rather than emitting a separate prefix. */
        if (mag == 0) {
            if (f.has_prec) {
                min_digits = (f.prec > 0) ? (size_t)f.prec : 1u;
            } else {
                min_digits = 1;
            }
        } else {
            size_t need = nd + 1u;
            if (f.has_prec) {
                size_t p = (size_t)f.prec;
                min_digits = p > need ? p : need;
            } else {
                min_digits = need;
            }
        }
    } else {
        if (base == 16 && f.hash && mag != 0) {
            prefix_len = 2;
            prefix0 = '0';
            prefix1 = upper ? 'X' : 'x';
        }

        if (f.has_prec) {
            if (f.prec == 0 && mag == 0) {
                suppress_digits = 1;
            } else {
                size_t p = (size_t)f.prec;
                min_digits = p > nd ? p : nd;
            }
        } else {
            min_digits = nd;
        }
    }

    size_t digits_len = suppress_digits ? 0u : min_digits;
    size_t total = sign_len + prefix_len + digits_len;
    size_t field_pad = 0;

    if (f.has_width && f.width > total) {
        field_pad = f.width - total;
    }

    if (f.minus) {
        if (sign_len) {
            emit_char(o, sign);
        }
        if (prefix_len) {
            emit_char(o, prefix0);
            emit_char(o, prefix1);
        }
        if (!suppress_digits) {
            emit_digits_padded(o, digits, nd, min_digits);
        }
        if (field_pad) {
            emit_repeat(o, ' ', field_pad);
        }
    } else if (f.zero && !f.has_prec && field_pad) {
        if (sign_len) {
            emit_char(o, sign);
        }
        if (prefix_len) {
            emit_char(o, prefix0);
            emit_char(o, prefix1);
        }
        emit_repeat(o, '0', field_pad);
        if (!suppress_digits) {
            emit_digits_padded(o, digits, nd, min_digits);
        }
    } else {
        if (field_pad) {
            emit_repeat(o, ' ', field_pad);
        }
        if (sign_len) {
            emit_char(o, sign);
        }
        if (prefix_len) {
            emit_char(o, prefix0);
            emit_char(o, prefix1);
        }
        if (!suppress_digits) {
            emit_digits_padded(o, digits, nd, min_digits);
        }
    }
}

static void emit_nil_pointer(struct out *o, struct spec f)
{
    static const char nil[] = "(nil)";
    size_t nil_len = 5;
    size_t field_pad = 0;

    if (f.has_width && f.width > nil_len) {
        field_pad = f.width - nil_len;
    }

    if (f.minus) {
        emit_str(o, nil, nil_len);
        if (field_pad) {
            emit_repeat(o, ' ', field_pad);
        }
    } else {
        if (field_pad) {
            emit_repeat(o, ' ', field_pad);
        }
        emit_str(o, nil, nil_len);
    }
}

int kvsnprintf(char *buf, size_t n, const char *fmt, va_list ap)
{
    struct out o;
    o.buf = buf;
    o.n = n;
    o.cap = n ? n - 1 : 0;
    o.pos = 0;
    o.wpos = 0;

    if (fmt == 0) {
        if (n > 0) {
            buf[0] = '\0';
        }
        return 0;
    }

    while (*fmt != '\0') {
        if (*fmt != '%') {
            emit_char(&o, *fmt++);
            continue;
        }

        fmt++; /* skip '%' */

        struct spec f;
        f.minus = 0;
        f.zero = 0;
        f.plus = 0;
        f.space = 0;
        f.hash = 0;
        f.width = 0;
        f.has_width = 0;
        f.prec = 0;
        f.has_prec = 0;

        for (;;) {
            switch (*fmt) {
            case '-': f.minus = 1; fmt++; break;
            case '0': f.zero = 1; fmt++; break;
            case '+': f.plus = 1; fmt++; break;
            case ' ': f.space = 1; fmt++; break;
            case '#': f.hash = 1; fmt++; break;
            default: goto flags_done;
            }
        }
    flags_done:;

        if (*fmt == '*') {
            int w = va_arg(ap, int);
            fmt++;
            if (w < 0) {
                f.minus = 1;
                w = -w;
            }
            f.width = (size_t)w;
            f.has_width = 1;
        } else {
            size_t w = 0;
            int has = 0;
            while (*fmt >= '0' && *fmt <= '9') {
                has = 1;
                w = w * 10u + (size_t)(*fmt - '0');
                fmt++;
            }
            if (has) {
                f.width = w;
                f.has_width = 1;
            }
        }

        if (*fmt == '.') {
            fmt++;
            if (*fmt == '*') {
                int p = va_arg(ap, int);
                fmt++;
                if (p >= 0) {
                    f.prec = p;
                    f.has_prec = 1;
                }
            } else {
                size_t p = 0;
                while (*fmt >= '0' && *fmt <= '9') {
                    p = p * 10u + (size_t)(*fmt - '0');
                    fmt++;
                }
                f.prec = (int)p;
                f.has_prec = 1;
            }
        }

        int len = LEN_NONE;
        if (*fmt == 'h') {
            if (fmt[1] == 'h') {
                len = LEN_HH;
                fmt += 2;
            } else {
                len = LEN_H;
                fmt++;
            }
        } else if (*fmt == 'l') {
            if (fmt[1] == 'l') {
                len = LEN_LL;
                fmt += 2;
            } else {
                len = LEN_L;
                fmt++;
            }
        } else if (*fmt == 'z') {
            len = LEN_Z;
            fmt++;
        }

        char conv = *fmt;
        if (conv != '\0') {
            fmt++;
        }

        switch (conv) {
        case 'd':
        case 'i': {
            intmax_t v = get_signed(ap, len);
            emit_integer(&o, magnitude(v), v < 0, 1, 10, 0, f);
            break;
        }
        case 'u': {
            uintmax_t v = get_unsigned(ap, len);
            emit_integer(&o, v, 0, 0, 10, 0, f);
            break;
        }
        case 'x': {
            uintmax_t v = get_unsigned(ap, len);
            emit_integer(&o, v, 0, 0, 16, 0, f);
            break;
        }
        case 'X': {
            uintmax_t v = get_unsigned(ap, len);
            emit_integer(&o, v, 0, 0, 16, 1, f);
            break;
        }
        case 'o': {
            uintmax_t v = get_unsigned(ap, len);
            emit_integer(&o, v, 0, 0, 8, 0, f);
            break;
        }
        case 'c': {
            int c = va_arg(ap, int);
            char ch = (char)c;
            size_t field_pad = 0;
            if (f.has_width && f.width > 1) {
                field_pad = f.width - 1;
            }
            if (f.minus) {
                emit_char(&o, ch);
                if (field_pad) {
                    emit_repeat(&o, ' ', field_pad);
                }
            } else {
                if (field_pad) {
                    emit_repeat(&o, ' ', field_pad);
                }
                emit_char(&o, ch);
            }
            break;
        }
        case 's': {
            const char *s = va_arg(ap, const char *);
            size_t slen;
            const char *out_s = s;

            if (s == 0) {
                if (f.has_prec) {
                    out_s = 0;
                    slen = 0;
                } else {
                    static const char nullstr[] = "(null)";
                    out_s = nullstr;
                    slen = 6;
                }
            } else {
                slen = kstrlen(s);
                if (f.has_prec && (size_t)f.prec < slen) {
                    slen = (size_t)f.prec;
                }
            }

            size_t field_pad = 0;
            if (f.has_width && f.width > slen) {
                field_pad = f.width - slen;
            }

            if (f.minus) {
                if (slen) {
                    emit_str(&o, out_s, slen);
                }
                if (field_pad) {
                    emit_repeat(&o, ' ', field_pad);
                }
            } else {
                if (field_pad) {
                    emit_repeat(&o, ' ', field_pad);
                }
                if (slen) {
                    emit_str(&o, out_s, slen);
                }
            }
            break;
        }
        case 'p': {
            void *ptr = va_arg(ap, void *);
            if (ptr == 0) {
                emit_nil_pointer(&o, f);
            } else {
                struct spec pf = f;
                uintmax_t v = (uintmax_t)(uintptr_t)ptr;
                pf.hash = 1;
                emit_integer(&o, v, 0, 1, 16, 0, pf);
            }
            break;
        }
        case '%':
            emit_char(&o, '%');
            break;
        case '\0':
            emit_char(&o, '%');
            break;
        default:
            emit_char(&o, '%');
            if (conv != '\0') {
                emit_char(&o, conv);
            }
            break;
        }
    }

    if (n > 0 && buf != 0) {
        buf[o.wpos] = '\0';
    }
    return (int)o.pos;
}

int ksnprintf(char *buf, size_t n, const char *fmt, ...)
{
    va_list ap;
    int r;

    va_start(ap, fmt);
    r = kvsnprintf(buf, n, fmt, ap);
    va_end(ap);
    return r;
}

```
