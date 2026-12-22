#include "e820.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define CK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
typedef struct e820_entry E;
static void eq(E *m, int n, const E *w, int k) { CK(n == k); for (int i = 0; i < k; i++) CK(m[i].addr == w[i].addr && m[i].len == w[i].len && m[i].type == w[i].type); }
int main(void) {
	E m[E820_MAX], c[E820_MAX];
	memset(m, 0, sizeof m); CK(e820_sanitize(m, 0) == 0);
	m[0] = (E){0x1000, 0x9000, 1}; m[1] = (E){0x3000, 0x1000, 2}; m[2] = (E){7, 0, 5}; eq(m, e820_sanitize(m, 3), (E[]){{0x1000, 0x2000, 1}, {0x3000, 0x1000, 2}, {0x4000, 0x6000, 1}}, 3);
	m[0] = (E){-0x1000ull, 0x1000, 2}; m[1] = (E){-0x3000ull, 0x2000, 2}; m[2] = (E){0, 0x10, 1}; eq(m, e820_sanitize(m, 3), (E[]){{0, 0x10, 1}, {-0x3000ull, 0x3000, 2}}, 2);
	m[0] = (E){0, ~0ull, 1}; m[1] = (E){~0ull, 1, 1}; m[2] = (E){5, 5, 3}; eq(m, e820_sanitize(m, 3), (E[]){{0, 5, 1}, {5, 5, 3}, {10, -10ull, 1}}, 3);
	m[0] = (E){5, 5, 1}; m[1] = (E){-0x1000ull, 0x1001, 1}; memcpy(c, m, sizeof m); CK(e820_sanitize(m, 2) == -1 && !memcmp(c, m, 2 * sizeof *m));
	CK(e820_sanitize(m, -1) == -1 && e820_sanitize(m, E820_MAX + 1) == -1);
	m[0] = (E){0, 10000, 1}; for (int i = 1; i < 64; i++) m[i] = (E){(uint64_t)i * 100, 10, 2}; memcpy(c, m, sizeof m);
	CK(e820_sanitize(m, 64) == -1 && !memcmp(c, m, sizeof m)); CK(e820_sanitize(m, 32) == 63);
	srand(3);
	for (int it = 0; it < 20000; it++) {
		int n = rand() % 9; unsigned char b[64] = {0}; E w[64]; int k = 0;
		for (int i = 0; i < n; i++) { int a = rand() % 40, l = rand() % 20, t = 1 + rand() % 4; m[i] = (E){a, l, t}; for (int j = a; j < a + l; j++) if (b[j] < t) b[j] = t; }
		for (int j = 0; j < 63; j++) if (b[j]) { if (k && w[k-1].addr + w[k-1].len == (uint64_t)j && w[k-1].type == b[j]) w[k-1].len++; else w[k++] = (E){j, 1, b[j]}; }
		eq(m, e820_sanitize(m, n), w, k);
	}
	puts("PASS"); return 0;
}
