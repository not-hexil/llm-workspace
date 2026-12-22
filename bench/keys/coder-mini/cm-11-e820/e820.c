#include "e820.h"
int e820_sanitize(struct e820_entry map[E820_MAX], int n)
{
	uint64_t pt[2 * E820_MAX]; struct e820_entry out[E820_MAX]; int np = 0, k = 0;
	if (n < 0 || n > E820_MAX) return -1;
	for (int i = 0; i < n; i++) {   /* pt holds first addresses and last addresses + 1 (0 = 2^64, skipped) */
		if (!map[i].len) continue;
		if (map[i].len - 1 > UINT64_MAX - map[i].addr) return -1;
		pt[np++] = map[i].addr;
		if (map[i].addr + map[i].len) pt[np++] = map[i].addr + map[i].len;
	}
	for (int i = 1; i < np; i++) { uint64_t v = pt[i]; int j = i; for (; j && pt[j-1] > v; j--) pt[j] = pt[j-1]; pt[j] = v; }
	for (int i = 0; i < np; i++) {
		if (i + 1 < np && pt[i+1] == pt[i]) continue;
		uint64_t a = pt[i], len = (i + 1 < np ? pt[i+1] : 0) - a; uint32_t t = 0;
		for (int j = 0; j < n; j++) if (map[j].len && map[j].addr <= a && a - map[j].addr < map[j].len && map[j].type > t) t = map[j].type;
		if (!t) continue;
		if (k && out[k-1].type == t && out[k-1].addr + out[k-1].len == a) { out[k-1].len += len; continue; }
		if (k == E820_MAX) return -1;
		out[k].addr = a; out[k].len = len; out[k++].type = t;
	}
	for (int i = 0; i < k; i++) map[i] = out[i];
	return k;
}
