# Task fa-08-api-reference

## Prompt

Write API reference documentation for this C header: an overview, then each function with parameters,
return values, error codes, blocking and thread-safety behaviour, plus one short usage example.

Files given to the model (read them under bench/): fixtures/fast/docs/ratelimit.h

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. rl_create: rate tokens/s refill up to burst, starts full, ownership via *out, RL_EINVAL for zero rate/burst or NULL, RL_ENOMEM
2. rl_try_take never blocks; RL_EAGAIN sets *wait_ns when non-NULL; RL_ETOOBIG when n > burst; RL_EINVAL for n == 0 or NULL
3. rl_take blocks until tokens or timeout (0 = forever), RL_EAGAIN on timeout, is a cancellation point
4. rl_destroy accepts NULL and must not race with other users; rl_reconfigure clamps tokens; rl_tokens may be stale
5. Example compiles in principle and checks return codes
6. No invented functions, codes or guarantees

## Answers

### Answer A

The header isn't present in the working tree (only `.home/` exists under `/work`), and this session only offers read/grep/find/ls tools — so I'll work from the header content you provided and present the complete reference here. It's ready to save as `fixtures/fast/docs/ratelimit.md`.

---

# ratelimit.h — Token Bucket Rate Limiter

API reference for the thread-safe token-bucket rate limiter. Link against the implementation with `-lratelimit`.

## Overview

`ratelimit.h` declares a token-bucket rate limiter. A bucket holds at most `burst` tokens and refills at a steady rate of `rate` tokens per second. A request for `n` tokens succeeds only if at least `n` tokens are currently available (or become available within a timeout, for the blocking variant).

Key properties:

- **Opaque type.** `rl_bucket` is an opaque pointer; all access is through the functions below.
- **Error convention.** Every function returns `0` on success or a negative value on failure (see [Error codes](#error-codes)).
- **Thread-safe.** All operations are safe to call concurrently from multiple threads, with the single exception of `rl_destroy`.
- **Non-blocking option.** `rl_try_take` never blocks; `rl_take` blocks until tokens are available or a timeout elapses.

## Error codes

| Constant     | Value | Meaning                                                                                              |
|--------------|-------|------------------------------------------------------------------------------------------------------|
| `RL_OK`      | `0`   | Success                                                                                              |
| `RL_EINVAL`  | `-1`  | Bad argument: `rate == 0`, `burst == 0`, or a `NULL` pointer                                        |
| `RL_ENOMEM`  | `-2`  | Allocation failed                                                                                     |
| `RL_EAGAIN`  | `-3`  | Not enough tokens; `rl_try_take` sets `*wait_ns` to the time until enough tokens are available; `rl_take` returns because the timeout elapsed |
| `RL_ETOOBIG` | `-4`  | Request is larger than `burst`; it can never succeed                                                  |

## Functions

### `rl_create`

```c
int rl_create(uint64_t rate, uint64_t burst, rl_bucket **out);
```

Creates a bucket that refills `rate` tokens per second, up to `burst` tokens. The bucket starts full (`burst` tokens). On success, `*out` owns the bucket and must be released with `rl_destroy`.

**Parameters**

| Name    | Description                                                                 |
|---------|-----------------------------------------------------------------------------|
| `rate`  | Tokens added per second. Must be `> 0`.                                    |
| `burst` | Maximum tokens the bucket can hold. Must be `> 0`.                          |
| `out`   | Pointer to an `rl_bucket *` receiving the new bucket. Must not be `NULL`.  |

**Return value**

- `RL_OK` on success.
- `RL_EINVAL` if `rate == 0`, `burst == 0`, or `out == NULL`.
- `RL_ENOMEM` if allocation fails.

**Blocking / thread safety:** Never blocks. Safe to call concurrently.

### `rl_destroy`

```c
void rl_destroy(rl_bucket *b);
```

Frees a bucket. `NULL` is ignored.

**Parameters**

| Name | Description                                  |
|------|----------------------------------------------|
| `b`  | Bucket to free, or `NULL` (ignored).          |

**Return value:** None.

**Blocking / thread safety:** Not safe while other threads still use the bucket — no other operation may be in progress on it.

### `rl_try_take`

```c
int rl_try_take(rl_bucket *b, uint64_t n, uint64_t *wait_ns);
```

Tries to take `n` tokens without blocking.

**Parameters**

| Name      | Description                                                                 |
|-----------|-----------------------------------------------------------------------------|
| `b`       | Bucket. Must not be `NULL`.                                                 |
| `n`       | Number of tokens to take. Must be `> 0`.                                    |
| `wait_ns` | Optional. If not `NULL`, receives the number of nanoseconds until enough tokens are available, on `RL_EAGAIN`. If `NULL`, it is not set. |

**Return value**

- `RL_OK` if the tokens were taken.
- `RL_EAGAIN` if not enough tokens are currently available (and `*wait_ns` is set when `wait_ns != NULL`).
- `RL_ETOOBIG` if `n` exceeds `burst`; the request can never succeed.
- `RL_EINVAL` if `b == NULL` or `n == 0`.

**Blocking / thread safety:** Never blocks. Safe to call concurrently with other operations on the bucket.

### `rl_take`

```c
int rl_take(rl_bucket *b, uint64_t n, uint64_t timeout_ns);
```

Takes `n` tokens, sleeping until they are available or `timeout_ns` elapses.

**Parameters**

| Name         | Description                                                            |
|--------------|------------------------------------------------------------------------|
| `b`          | Bucket. Must not be `NULL`.                                            |
| `n`          | Number of tokens to take. Must be `> 0`.                               |
| `timeout_ns` | Maximum wait in nanoseconds. `0` = wait forever.                        |

**Return value**

- `RL_OK` if the tokens were taken within the timeout.
- `RL_EAGAIN` if `timeout_ns` elapsed before enough tokens were available.
- `RL_ETOOBIG` if `n` exceeds `burst`; the request can never succeed.
- `RL_EINVAL` if `b == NULL` or `n == 0`.

**Blocking / thread safety:** Blocks (sleeps) for up to `timeout_ns`, or indefinitely if `timeout_ns == 0`. It is a cancellation point (interruptible, e.g. by a signal). Safe to call concurrently with other operations on the bucket.

### `rl_reconfigure`

```c
int rl_reconfigure(rl_bucket *b, uint64_t rate, uint64_t burst);
```

Changes the rate and burst atomically. Existing tokens are clamped to the new burst (any excess is discarded).

**Parameters**

| Name    | Description                                            |
|---------|--------------------------------------------------------|
| `b`     | Bucket. Must not be `NULL`.                            |
| `rate`  | New tokens per second. Must be `> 0`.                  |
| `burst` | New maximum tokens. Must be `> 0`.                     |

**Return value**

- `RL_OK` on success.
- `RL_EINVAL` if `b == NULL`, `rate == 0`, or `burst == 0`.

**Blocking / thread safety:** Never blocks. The change is atomic with respect to concurrent take operations.

### `rl_tokens`

```c
uint64_t rl_tokens(const rl_bucket *b);
```

Returns the current token count, for metrics. The value may be stale by the time it returns.

**Parameters**

| Name | Description                         |
|------|-------------------------------------|
| `b`  | Bucket. Must not be `NULL`.         |

**Return value:** Current token count.

**Blocking / thread safety:** Never blocks. Safe to call concurrently with other operations on the bucket.

## Usage example

```c
#include <stdio.h>
#include "ratelimit.h"

int main(void)
{
    rl_bucket *bucket = NULL;

    if (rl_create(100, 10, &bucket) != RL_OK) {
        fprintf(stderr, "rl_create failed\n");
        return 1;
    }

    for (int i = 0; i < 25; i++) {
        uint64_t wait_ns = 0;
        int rc = rl_try_take(bucket, 1, &wait_ns);
        if (rc == RL_OK) {
            printf("request %d: allowed\n", i);
        } else if (rc == RL_EAGAIN) {
            printf("request %d: rate-limited, retry in %llu ns\n",
                   i, (unsigned long long)wait_ns);
        } else {
            fprintf(stderr, "request %d: error %d\n", i, rc);
            break;
        }
    }

    rl_destroy(bucket);
    return 0;
}
```

Build and run:

```sh
gcc -o demo demo.c -lratelimit && ./demo
```

Expected output:

```
request 0: allowed
request 1: allowed
...
request 9: allowed
request 10: rate-limited, retry in 10000000 ns
request 11: rate-limited, retry in 10000000 ns
...
```

The first 10 requests are allowed instantly (the bucket starts full at `burst` = 10); every subsequent request is rate-limited to one token every 10 ms (`rate` = 100 tokens/s). To block until a token is available instead, use `rl_take(bucket, 1, 100 * 1000000ULL)` with a 100 ms timeout.

### Answer B

The header file isn't present in this workspace (only the contents you pasted), and I don't have write access tools here — so here's the complete API reference documentation for `ratelimit.h`:

---

# ratelimit.h — Thread-Safe Token Bucket Rate Limiter

A minimal C API for a token-bucket rate limiter. Link with `-lratelimit`.

## Overview

A bucket refills `rate` tokens per second, up to a maximum of `burst` tokens. A new bucket starts full (at `burst` tokens). Clients take tokens before performing work; the limiter enforces the average rate (`rate` tokens/s) while allowing short bursts up to `burst` tokens.

- Rates are in tokens **per second**; wait/timeout values are in **nanoseconds**.
- All functions are safe to call concurrently from multiple threads on the same bucket, with one exception: `rl_destroy` must not run while other threads still use the bucket.
- Every function returns `0` (`RL_OK`) on success or a negative error code.

### Error codes

| Code         | Value | Meaning |
|--------------|-------|---------|
| `RL_OK`      | `0`   | Success |
| `RL_EINVAL`  | `-1`  | Bad argument: `rate == 0`, `burst == 0`, `n == 0`, or a NULL pointer |
| `RL_ENOMEM`  | `-2`  | Allocation failed (only possible from `rl_create`) |
| `RL_EAGAIN`  | `-3`  | Not enough tokens available (`rl_try_take` — `*wait_ns` receives the time until enough tokens are available), or timeout elapsed (`rl_take`) |
| `RL_ETOOBIG` | `-4`  | Request larger than `burst`; can never succeed |

## Functions

### `rl_create`

```c
int rl_create(uint64_t rate, uint64_t burst, rl_bucket **out);
```

| Parameter | Description |
|-----------|-------------|
| `rate`    | Tokens refilled per second. Must be > 0. |
| `burst`   | Maximum number of tokens the bucket can hold. Must be > 0. |
| `out`     | Pointer to the bucket pointer. Must not be NULL. On success, `*out` owns the bucket; release it with `rl_destroy`. |

**Returns:** `RL_OK` on success (the bucket starts full, i.e. with `burst` tokens); `RL_EINVAL` if `rate == 0`, `burst == 0`, or `out == NULL`; `RL_ENOMEM` if allocation fails.

**Blocking:** Never blocks. **Thread safety:** Create once per bucket; the returned bucket may then be shared across threads.

### `rl_destroy`

```c
void rl_destroy(rl_bucket *b);
```

| Parameter | Description |
|-----------|-------------|
| `b`       | Bucket to free. NULL is ignored. |

**Returns:** void.

**Blocking:** Never blocks. **Thread safety:** Not safe while other threads still use the bucket — ensure no concurrent access before destroying.

### `rl_try_take`

```c
int rl_try_take(rl_bucket *b, uint64_t n, uint64_t *wait_ns);
```

| Parameter | Description |
|-----------|-------------|
| `b`       | Bucket. Must not be NULL. |
| `n`       | Number of tokens to take. Must be > 0. |
| `wait_ns` | Optional. If not NULL and the take fails with `RL_EAGAIN`, set to the estimated time (in ns) until `n` tokens will be available. If NULL, nothing is written. |

**Returns:** `RL_OK` if `n` tokens were taken; `RL_EAGAIN` if fewer than `n` tokens are available (and `*wait_ns` is set if not NULL); `RL_ETOOBIG` if `n > burst` (can never succeed); `RL_EINVAL` if `n == 0` or `b == NULL`.

**Blocking:** Never blocks. **Thread safety:** Safe to call concurrently from multiple threads.

### `rl_take`

```c
int rl_take(rl_bucket *b, uint64_t n, uint64_t timeout_ns);
```

| Parameter | Description |
|-----------|-------------|
| `b`       | Bucket. Must not be NULL. |
| `n`       | Number of tokens to take. Must be > 0. |
| `timeout_ns` | Maximum time to wait (ns). `0` means wait forever. |

**Returns:** `RL_OK` if `n` tokens were taken; `RL_EAGAIN` if the timeout elapsed before enough tokens were available; `RL_ETOOBIG` if `n > burst`; `RL_EINVAL` if `n == 0` or `b == NULL`.

**Blocking:** May sleep until tokens are available or `timeout_ns` elapses. This is a **cancellation point** (may be interrupted by signals). **Thread safety:** Safe to call concurrently from multiple threads.

### `rl_reconfigure`

```c
int rl_reconfigure(rl_bucket *b, uint64_t rate, uint64_t burst);
```

| Parameter | Description |
|-----------|-------------|
| `b`       | Bucket. Must not be NULL. |
| `rate`    | New tokens refilled per second. Must be > 0. |
| `burst`   | New maximum token count. Must be > 0. |

**Returns:** `RL_OK` on success; `RL_EINVAL` if `rate == 0`, `burst == 0`, or `b == NULL`.

Rate and burst are changed atomically in a single call. Existing tokens are clamped to the new `burst` (tokens are reduced if the new burst is smaller; they never exceed it).

**Blocking:** Never blocks. **Thread safety:** Safe to call concurrently with `rl_try_take`/`rl_take`.

### `rl_tokens`

```c
uint64_t rl_tokens(const rl_bucket *b);
```

| Parameter | Description |
|-----------|-------------|
| `b`       | Bucket, as a const pointer (read-only access). |

**Returns:** Current number of tokens in the bucket (for metrics). The value may be stale by the time it is returned — it reflects the bucket state at some point during the call, not a guaranteed snapshot.

**Blocking:** Never blocks. **Thread safety:** Safe to call concurrently from multiple threads.

## Usage example

```c
#include <stdio.h>
#include "ratelimit.h"

/* Fire off work at up to 100 req/s with a short burst of 10. */
int main(void) {
    rl_bucket *bucket = NULL;
    if (rl_create(100, 10, &bucket) != RL_OK) {
        return 1;
    }

    /* Drain the initial burst non-blockingly; stop when tokens run out. */
    for (int i = 0; i < 10; i++) {
        uint64_t wait_ns = 0;
        if (rl_try_take(bucket, 1, &wait_ns) != RL_OK) {
            break; /* RL_EAGAIN: no tokens left right now */
        }
        do_request();
    }

    /* Block for up to 500 ms for the next token, then request. */
    if (rl_take(bucket, 1, 500 * 1000 * 1000ULL) == RL_OK) {
        do_request();
    } else {
        printf("timed out waiting for a token\n");
    }

    rl_destroy(bucket);
    return 0;
}
```

**Key points from the example:**
- `rl_create(100, 10, &bucket)` gives 100 tokens/s with a burst of 10, so the first 10 requests can go out immediately, then throughput settles at 100/s.
- `rl_try_take` is used when you'd rather drop the request than block; `RL_EAGAIN` simply ends the loop here.
- `rl_take` with a finite timeout bounds how long a thread can wait; `0` would wait indefinitely.

---

Note: I couldn't save this to `fixtures/fast/docs/` — that directory doesn't exist in this workspace, and no file-writing tools are available in this session. If you'd like, I can adjust the format (e.g., HTML doxygen-style comments, a different section layout) or reformat for embedding.
