# Task co-c03-fixed-pool

## Prompt

Implement the fixed-size block pool in pool.hpp (header-only, C++20). The contract is in the header
comment. Keep the public API; add members as needed. ./run.sh builds tests/*.cpp with ASan+UBSan.

Files given to the model (read them under bench/): fixtures/coder/fixed-pool/pool.hpp, fixtures/coder/fixed-pool/tests/basic.cpp

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Stride rounds block size up to the alignment; storage from aligned operator new (or equivalent)
2. Double free detected with per-block state (bitmap/flags), not by scanning the free list
3. No misaligned or type-punned access to free-block memory (index stack, memcpy, or out-of-line metadata)

## Answers

### Answer A

Automated tests: PASS

```
== basic (asan+ubsan)
== hidden (asan+ubsan)
PASS

```

Done. `./run.sh` passes (ASan+UBSan, and also verified with `TSAN=1`), and `tests/` is untouched.

## Summary

Implemented the fixed-size block pool in `pool.hpp` (header-only, C++20), keeping the public API intact.

**Design decisions:**

- **Single constructor allocation** — one `operator new(total, std::align_val_t(align))` covers blocks + all bookkeeping. Blocks are laid out first so they inherit the aligned base.
- **Stride padding** — `stride_ = round_up(block_size, align)`, so every block start (`base + i*stride`) is `align`-aligned regardless of the `block_size`/`align` combination (e.g. `block_size=3, align=64` works).
- **Bookkeeping kept out of the blocks** — a bitmap (1 bit/block, `1`=free) plus a LIFO index stack, placed after the blocks at offsets padded to `alignof(size_t)`. This directly addresses the header's warning: with `block_size=1` or small `align`, in-block metadata would risk OOB and misaligned accesses (UBSan/ASan). All accesses are properly aligned; address math uses `uintptr_t`.
- **O(1) operations** — `allocate()` pops the stack; `deallocate()` validates via range + `off % stride == 0` + free-bit check, then pushes; `available()` and `owns()` are direct.
- **`deallocate` throws `std::invalid_argument`** for null, out-of-pool, non-block-start, and double-free.
- **`owns`** returns true only for pointers inside an actual block (inter-block padding is not owned), matching the contract's "inside this pool's blocks".
- Non-copyable; destructor releases via matching aligned `operator delete`.

I also validated extra edge cases (block_size=1, block_size<align, align=64, count=0, block_size==align, LIFO reuse, padding/gap pointers) under ASan+UBSan and TSan with a scratch test, then removed it.

File `pool.hpp` as left by the model:

```
// Fixed-size block pool (no general-purpose allocation after construction). Header-only, C++20.
//
// Contract:
// - `FixedPool(block_size, align, count)`: `count` blocks of `block_size` bytes (>= 1, any value, e.g. 3),
//   each aligned to `align` (power of two). Memory for all blocks is obtained once, in the constructor.
// - `allocate()` returns a free block or nullptr when all are in use. O(1).
// - `deallocate(p)` returns a block. It throws std::invalid_argument when p is null, not a block start of
//   this pool, or already free (double free). O(1).
// - `available()` = number of free blocks; `owns(p)` = p points anywhere inside this pool's blocks.
// - Must be clean under ASan and UBSan with any block_size/align combination (watch misaligned
//   accesses if you keep bookkeeping inside free blocks).
// - Non-copyable; the destructor releases the memory.
#pragma once

#include <cstddef>
#include <cstdint>
#include <new>
#include <stdexcept>

class FixedPool {
public:
    FixedPool(std::size_t block_size, std::size_t align, std::size_t count);
    ~FixedPool();
    FixedPool(const FixedPool&) = delete;
    FixedPool& operator=(const FixedPool&) = delete;

    void* allocate();
    void deallocate(void* p);
    std::size_t available() const;
    bool owns(const void* p) const;

private:
    static std::size_t round_up(std::size_t v, std::size_t m) {
        return (v + m - 1) / m * m;
    }

    unsigned char* block_at(std::size_t idx) { return base_ + idx * stride_; }
    const unsigned char* block_at(std::size_t idx) const { return base_ + idx * stride_; }

    // Free bits live outside the blocks (a separate bitmap), so no bookkeeping is
    // ever stored inside a block: blocks may be 1 byte and/or misaligned relative
    // to any pointer type, and in-block metadata would risk OOB/misaligned access.
    bool is_free(std::size_t idx) const {
        return (bitmap_[idx >> 3] >> (idx & 7)) & 1u;
    }
    void mark_free(std::size_t idx) {
        bitmap_[idx >> 3] |= static_cast<unsigned char>(1u << (idx & 7));
    }
    void mark_used(std::size_t idx) {
        bitmap_[idx >> 3] &= static_cast<unsigned char>(~(1u << (idx & 7)));
    }

    // One allocation made in the constructor, laid out as:
    //   [ blocks: count * stride_ ][pad][ bitmap: (count+7)/8 ][pad][ stack: count * sizeof(size_t) ]
    // Blocks come first so they inherit the aligned base; stride_ is a multiple of
    // align_, so every block start is align_-aligned. The bitmap/stack offsets are
    // padded to alignof(size_t) so all bookkeeping accesses are properly aligned.
    unsigned char* base_ = nullptr;   // start of the allocation == start of block 0
    unsigned char* bitmap_ = nullptr; // one bit per block, 1 = free
    std::size_t* stack_ = nullptr;    // LIFO stack of indices of free blocks
    std::size_t block_size_ = 0;
    std::size_t align_ = 1;
    std::size_t count_ = 0;
    std::size_t stride_ = 0;          // round_up(block_size_, align_)
    std::size_t free_count_ = 0;
};

inline FixedPool::FixedPool(std::size_t block_size, std::size_t align, std::size_t count)
    : block_size_(block_size), align_(align), count_(count) {
    stride_ = round_up(block_size, align);
    constexpr std::size_t sa = alignof(std::size_t);
    const std::size_t blocks_bytes = stride_ * count_;
    const std::size_t bmp_bytes = (count_ + 7) / 8;
    const std::size_t bmp_off = round_up(blocks_bytes, sa);
    const std::size_t stack_off = round_up(bmp_off + bmp_bytes, sa);
    const std::size_t total = stack_off + count_ * sizeof(std::size_t);
    base_ = static_cast<unsigned char*>(::operator new(total, std::align_val_t(align_)));
    bitmap_ = base_ + bmp_off;
    stack_ = reinterpret_cast<std::size_t*>(base_ + stack_off);
    for (std::size_t i = 0; i < bmp_bytes; ++i) bitmap_[i] = 0xFF; // all blocks start free
    for (std::size_t i = 0; i < count_; ++i) stack_[i] = i;
    free_count_ = count_;
}

inline FixedPool::~FixedPool() {
    ::operator delete(base_, std::align_val_t(align_));
}

inline void* FixedPool::allocate() {
    if (free_count_ == 0) return nullptr;
    const std::size_t idx = stack_[--free_count_];
    mark_used(idx);
    return block_at(idx);
}

inline void FixedPool::deallocate(void* p) {
    if (p == nullptr) throw std::invalid_argument("FixedPool::deallocate: null pointer");
    const auto a = reinterpret_cast<std::uintptr_t>(p);
    const auto b = reinterpret_cast<std::uintptr_t>(base_);
    if (a < b) throw std::invalid_argument("FixedPool::deallocate: pointer before pool");
    const std::size_t off = static_cast<std::size_t>(a - b);
    if (off >= stride_ * count_) throw std::invalid_argument("FixedPool::deallocate: pointer outside pool");
    if (off % stride_ != 0) throw std::invalid_argument("FixedPool::deallocate: not a block start");
    const std::size_t idx = off / stride_;
    if (is_free(idx)) throw std::invalid_argument("FixedPool::deallocate: block already free");
    mark_free(idx);
    stack_[free_count_++] = idx;
}

inline std::size_t FixedPool::available() const {
    return free_count_;
}

inline bool FixedPool::owns(const void* p) const {
    if (p == nullptr) return false;
    const auto a = reinterpret_cast<std::uintptr_t>(p);
    const auto b = reinterpret_cast<std::uintptr_t>(base_);
    if (a < b) return false;
    const std::size_t off = static_cast<std::size_t>(a - b);
    if (off >= stride_ * count_) return false;
    // Inside the pool's region; owned only if it falls within one of the blocks
    // (the inter-block padding up to the next aligned start is not part of a block).
    return (off % stride_) < block_size_;
}
```
