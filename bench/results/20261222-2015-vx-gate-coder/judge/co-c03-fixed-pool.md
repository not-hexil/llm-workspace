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

All tests pass. Summary:

**Implemented `pool.hpp`** — a fixed-size block pool:

- **Single block allocation**: one `::operator new` for `count × stride` bytes, where `stride = round_up(block_size, align)` guarantees every block start is `align`-aligned. Uses over-aligned `operator new(size, align_val_t)` only when `align > alignof(max_align_t)`.
- **O(1) allocate/deallocate**: a singly-linked free list (`head_` + `next_` index array) with a per-block `state_` array (free/in-use) for O(1) double-free detection — bookkeeping kept *outside* block memory so user writes and small/odd alignments can't corrupt it or cause misaligned accesses.
- **Validation in `deallocate`**: throws `std::invalid_argument` for null pointers, pointers outside the pool (unsigned wraparound handles pointers before `base_`), non-block-start pointers, and double frees.
- **`owns`**: O(1) index/offset computation; true only within a block's actual `block_size` bytes (padding excluded).
- Exception-safe constructor (frees block memory if bookkeeping allocation fails), non-copyable, destructor releases everything with matching aligned/plains `operator delete`.

Verified with `./run.sh` (ASan+UBSan, leak detection) plus extra edge-case checks: `block_size=3`, aligns 1/8/64, `count=0`, invalid-pointer throws, and reuse-after-free.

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
    FixedPool(std::size_t block_size, std::size_t align, std::size_t count)
        : block_size_(block_size),
          align_(align),
          count_(count),
          available_(count),
          head_(0),
          aligned_alloc_(align > alignof(std::max_align_t)),
          base_(nullptr),
          state_(nullptr),
          next_(nullptr) {
        if (block_size == 0)
            throw std::invalid_argument("FixedPool: block_size must be >= 1");
        if (align == 0 || (align & (align - 1)) != 0)
            throw std::invalid_argument("FixedPool: align must be a power of two");

        // Round block_size up to a multiple of align so every block start keeps the
        // required alignment without ever touching memory outside a block.
        stride_ = (block_size + align - 1) / align * align;
        const std::size_t total = stride_ * count_;

        void* raw = nullptr;
        try {
            if (aligned_alloc_)
                raw = ::operator new(total != 0 ? total : 1, std::align_val_t(align));
            else
                raw = ::operator new(total != 0 ? total : 1);
        } catch (...) {
            throw;
        }
        base_ = raw;

        // Bookkeeping lives outside the block memory (never inside blocks, so
        // misaligned accesses and user writes to block contents can't corrupt it).
        try {
            state_ = static_cast<unsigned char*>(::operator new(count_ != 0 ? count_ : 1));
            next_ = static_cast<std::size_t*>(::operator new(count_ != 0 ? count_ * sizeof(std::size_t) : 1));
        } catch (...) {
            ::operator delete(state_);
            if (aligned_alloc_)
                ::operator delete(base_, std::align_val_t(align));
            else
                ::operator delete(base_);
            throw;
        }

        // Build a singly-linked free list: 0 -> 1 -> ... -> count-1.
        for (std::size_t i = 0; i < count_; ++i) {
            state_[i] = 1; // free
            next_[i] = (i + 1 < count_) ? (i + 1) : kNil;
        }
    }

    ~FixedPool() {
        if (aligned_alloc_)
            ::operator delete(base_, std::align_val_t(align_));
        else
            ::operator delete(base_);
        ::operator delete(state_);
        ::operator delete(next_);
    }

    FixedPool(const FixedPool&) = delete;
    FixedPool& operator=(const FixedPool&) = delete;

    void* allocate() {
        if (available_ == 0)
            return nullptr;
        const std::size_t idx = head_;
        head_ = next_[idx];
        state_[idx] = 0; // in use
        --available_;
        return static_cast<char*>(base_) + idx * stride_;
    }

    void deallocate(void* p) {
        if (p == nullptr)
            throw std::invalid_argument("FixedPool::deallocate: null pointer");

        const std::uintptr_t off = reinterpret_cast<std::uintptr_t>(p) -
                                   reinterpret_cast<std::uintptr_t>(base_);
        const std::size_t total = stride_ * count_;
        // Unsigned wrap makes any pointer before base_ huge, so it fails the range check.
        if (off >= total)
            throw std::invalid_argument("FixedPool::deallocate: pointer not from this pool");

        const std::size_t idx = static_cast<std::size_t>(off) / stride_;
        const std::size_t rel = static_cast<std::size_t>(off) % stride_;
        if (rel != 0)
            throw std::invalid_argument("FixedPool::deallocate: not a block start");
        if (state_[idx] != 0)
            throw std::invalid_argument("FixedPool::deallocate: block already free");

        state_[idx] = 1; // free
        next_[idx] = head_;
        head_ = idx;
        ++available_;
    }

    std::size_t available() const { return available_; }

    bool owns(const void* p) const {
        if (p == nullptr || count_ == 0)
            return false;
        const std::uintptr_t off = reinterpret_cast<std::uintptr_t>(p) -
                                   reinterpret_cast<std::uintptr_t>(base_);
        if (off >= stride_ * count_)
            return false;
        return (off % stride_) < static_cast<std::uintptr_t>(block_size_);
    }

private:
    static constexpr std::size_t kNil = static_cast<std::size_t>(-1);

    std::size_t block_size_;
    std::size_t align_;
    std::size_t count_;
    std::size_t stride_;      // block_size_ rounded up to a multiple of align_
    std::size_t available_;
    std::size_t head_;        // index of first free block, kNil if none
    bool aligned_alloc_;
    void* base_;
    unsigned char* state_;    // 1 = free, 0 = in use
    std::size_t* next_;       // free-list next index (kNil = end)
};

```
