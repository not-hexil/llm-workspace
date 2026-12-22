#include "strbuf.h"
#include <stdlib.h>
#include <string.h>

void sb_init(struct strbuf *sb) { sb->data = NULL; sb->len = sb->cap = 0; }

static int reserve(struct strbuf *sb, size_t extra)
{
	size_t need = sb->len + extra;
	if (need <= sb->cap)
		return 0;
	size_t cap = sb->cap ? sb->cap : 16;
	while (cap < need)
		cap *= 2;
	char *p = realloc(sb->data, cap);
	if (!p)
		return -1;
	sb->data = p;
	sb->cap = cap;
	return 0;
}

int sb_append(struct strbuf *sb, const char *s, size_t n)
{
	if (reserve(sb, n))
		return -1;
	memcpy(sb->data + sb->len, s, n);
	sb->len += n;
	sb->data[sb->len] = '\0';
	return 0;
}

int sb_insert(struct strbuf *sb, size_t pos, const char *s, size_t n)
{
	if (pos > sb->len || reserve(sb, n))
		return -1;
	memmove(sb->data + pos + n, sb->data + pos, sb->len - pos);
	memcpy(sb->data + pos, s, n);
	sb->len += n;
	return 0;
}

int sb_replace_all(struct strbuf *sb, char from, const char *to)
{
	size_t n = strlen(to);
	for (size_t i = 0; i < sb->len; i++) {
		if (sb->data[i] != from)
			continue;
		memmove(sb->data + i, sb->data + i + 1, sb->len - i);
		sb->len--;
		if (sb_insert(sb, i, to, n))
			return -1;
	}
	return 0;
}

void sb_free(struct strbuf *sb) { free(sb->data); }
