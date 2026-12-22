#include "strbuf.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define CK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#define EQ(sb, s) CK((sb).len == strlen(s) && !strcmp((sb).data, s))
int main(void) {
	struct strbuf b; sb_init(&b);
	for (int i = 0; i < 100; i++) CK(!sb_append(&b, "x", 1) && b.len == (size_t)i + 1 && strlen(b.data) == b.len);
	sb_free(&b); CK(!sb_append(&b, "0123456789abcdef", 16)); EQ(b, "0123456789abcdef");
	CK(!sb_append(&b, b.data, b.len)); EQ(b, "0123456789abcdef0123456789abcdef");
	sb_free(&b); CK(!sb_append(&b, "hello", 5)); CK(!sb_insert(&b, 0, ">> ", 3)); EQ(b, ">> hello");
	CK(!sb_insert(&b, 8, "!", 1)); EQ(b, ">> hello!"); CK(sb_insert(&b, 10, "z", 1) == -1); EQ(b, ">> hello!");
	sb_free(&b); CK(!sb_append(&b, "abcdef", 6)); CK(!sb_insert(&b, 2, b.data + 1, 4)); EQ(b, "abbcdecdef");
	for (int i = 0; i < 4; i++) CK(!sb_insert(&b, 3, b.data, b.len));
	CK(b.len == 160 && b.data[160] == 0);
	sb_free(&b); CK(!sb_append(&b, "a.b.c.", 6)); CK(!sb_replace_all(&b, '.', "..")); EQ(b, "a..b..c..");
	CK(!sb_replace_all(&b, '.', "")); EQ(b, "abc");
	size_t len = b.len; CK(sb_append(&b, "q", SIZE_MAX - 1) == -1); CK(b.len == len); EQ(b, "abc");
	sb_free(&b); sb_free(&b); CK(!sb_insert(&b, 0, "k", 1)); EQ(b, "k"); sb_free(&b);
	CK(!sb_replace_all(&b, 'a', "b")); CK(!sb_append(&b, "", 0)); CK(b.data && b.data[0] == 0); sb_free(&b);
	puts("PASS"); return 0;
}
