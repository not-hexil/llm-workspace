/* Freestanding snprintf subset for a kernel (C17). FIXED header: implement kprintf.c.
 *
 * Contract: behave exactly like C's snprintf/vsnprintf for this subset, without calling any libc
 * function (the kernel has no libc; only <stdarg.h>, <stddef.h>, <stdint.h> are allowed):
 * - conversions: %d %i %u %x %X %o %c %s %p %%
 * - flags: '-' (left-justify), '0' (zero pad; ignored with '-' or when a precision is given for integers),
 *   '+', ' ' (sign for signed conversions), '#' (0x/0X prefix for x/X, leading 0 for o)
 * - field width and precision as decimal digits or '*' (int argument; negative width means '-' flag,
 *   negative precision means none). Precision for %s limits characters read; for integers it is the
 *   minimum number of digits (precision 0 with value 0 prints no digits).
 * - length modifiers: hh h l ll z
 * - %p prints like glibc: "0x" followed by lowercase hex without padding, and "(nil)" for NULL.
 * - Return value: number of characters that would have been written given unlimited space (excluding
 *   the NUL). At most n-1 characters are stored and the output is always NUL-terminated when n > 0.
 *   buf may be NULL when n == 0.
 */
#pragma once
#include <stdarg.h>
#include <stddef.h>

int kvsnprintf(char *buf, size_t n, const char *fmt, va_list ap);
int ksnprintf(char *buf, size_t n, const char *fmt, ...);
