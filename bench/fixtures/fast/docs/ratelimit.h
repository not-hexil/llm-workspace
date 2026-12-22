/* ratelimit.h - token-bucket rate limiter, thread-safe. Link with -lratelimit. */
#ifndef RATELIMIT_H
#define RATELIMIT_H
#include <stdint.h>
#include <stddef.h>

typedef struct rl_bucket rl_bucket;    /* opaque */

/* Error codes: all functions return 0 on success or a negative value. */
#define RL_OK        0
#define RL_EINVAL   -1   /* bad argument (rate == 0, burst == 0, NULL pointer) */
#define RL_ENOMEM   -2   /* allocation failed */
#define RL_EAGAIN   -3   /* not enough tokens; *wait_ns receives the time until enough are available */
#define RL_ETOOBIG  -4   /* request larger than burst: can never succeed */

/* Create a bucket that refills `rate` tokens per second up to `burst` tokens. Starts full.
   On success *out owns the bucket; free it with rl_destroy. */
int rl_create(uint64_t rate, uint64_t burst, rl_bucket **out);

/* Free a bucket. NULL is ignored. Not safe while other threads still use the bucket. */
void rl_destroy(rl_bucket *b);

/* Try to take `n` tokens without blocking. Returns RL_OK, RL_EAGAIN (and sets *wait_ns if wait_ns is
   not NULL), RL_ETOOBIG or RL_EINVAL (n == 0 or b == NULL). Never blocks. */
int rl_try_take(rl_bucket *b, uint64_t n, uint64_t *wait_ns);

/* Take `n` tokens, sleeping until they are available or `timeout_ns` elapses (0 = wait forever).
   Returns RL_OK, RL_EAGAIN on timeout, RL_ETOOBIG or RL_EINVAL. Cancellation point. */
int rl_take(rl_bucket *b, uint64_t n, uint64_t timeout_ns);

/* Change rate and burst atomically. Existing tokens are clamped to the new burst. */
int rl_reconfigure(rl_bucket *b, uint64_t rate, uint64_t burst);

/* Current token count, for metrics. The value may be stale by the time it returns. */
uint64_t rl_tokens(const rl_bucket *b);

#endif
