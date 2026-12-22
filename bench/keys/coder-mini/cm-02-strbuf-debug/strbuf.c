#include "strbuf.h"
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
void sb_init(struct strbuf *sb) { sb->data = NULL; sb->len = sb->cap = 0; }
int sb_insert(struct strbuf *sb, size_t pos, const char *s, size_t n)
{
	if (pos > sb->len || n > SIZE_MAX / 4 || sb->len > SIZE_MAX / 4) return -1;
	size_t need = sb->len + n + 1, cap = sb->cap ? sb->cap : 16;
	while (cap < need) cap *= 2;
	char *p = malloc(cap);
	if (!p) return -1;
	if (pos) memcpy(p, sb->data, pos);
	if (n) memcpy(p + pos, s, n);
	if (sb->len - pos) memcpy(p + pos + n, sb->data + pos, sb->len - pos);
	p[sb->len + n] = 0;
	free(sb->data);
	sb->data = p; sb->cap = cap; sb->len += n;
	return 0;
}
int sb_append(struct strbuf *sb, const char *s, size_t n) { return sb_insert(sb, sb->len, s, n); }
int sb_replace_all(struct strbuf *sb, char from, const char *to)
{
	struct strbuf o; sb_init(&o);
	if (!sb->len) return 0;
	for (size_t i = 0; i < sb->len; i++)
		if (sb->data[i] == from ? sb_append(&o, to, strlen(to)) : sb_append(&o, sb->data + i, 1)) { sb_free(&o); return -1; }
	sb_free(sb); *sb = o; return 0;
}
void sb_free(struct strbuf *sb) { free(sb->data); sb_init(sb); }
