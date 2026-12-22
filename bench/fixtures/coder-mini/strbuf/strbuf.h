/* Growable byte string. data is always NUL-terminated once anything was added; len excludes the NUL.
 * Functions return 0, or -1 on allocation failure or bad arguments, and then leave the buffer unchanged. */
#include <stddef.h>
struct strbuf { char *data; size_t len, cap; };
void sb_init(struct strbuf *sb);
int sb_append(struct strbuf *sb, const char *s, size_t n);              /* s may point into sb->data */
int sb_insert(struct strbuf *sb, size_t pos, const char *s, size_t n);  /* pos > len is -1; s may point into sb->data */
int sb_replace_all(struct strbuf *sb, char from, const char *to);       /* every `from` becomes the string `to` */
void sb_free(struct strbuf *sb);                                        /* the buffer is reusable afterwards */
