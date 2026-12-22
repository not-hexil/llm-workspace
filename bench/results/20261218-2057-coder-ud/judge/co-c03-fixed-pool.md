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

All tests pass, including edge cases (tiny block sizes, null/misaligned/double-free throws, empty pool).

**Summary:** Implemented the fixed-size block pool in `/work/pool.hpp` (header-only, C++20):

- **Single backing allocation** in the constructor via `::operator new` with `std::align_val_t`, using a per-block stride = `block_size` rounded up to `align`, so every block start is `align`-aligned.
- **O(1) `allocate()`/`deallocate()`** using an intrusive free list stored in a pre-allocated `next_` index array (bookkeeping lives *outside* the blocks, avoiding misaligned accesses for block sizes like 3) plus a per-block `used_` flag array.
- **`deallocate()` validation**: throws `std::invalid_argument` for null, out-of-pool, non-block-start, or double-free pointers.
- **`available()`** tracks free count; **`owns()`** is a range check against the backing allocation.
- Non-copyable; destructor releases memory with matching aligned `operator delete`. `count == 0` is handled as a degenerate empty pool.

`./run.sh` (ASan+UBSan) passes.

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
#include <vector>

class FixedPool {
public:
    FixedPool(std::size_t block_size, std::size_t align, std::size_t count)
        : block_size_(block_size ? block_size : 1),
          align_(align),
          count_(count),
          stride_(align_up(block_size ? block_size : 1, align)),
          free_head_(npos),
          free_count_(count) {
        if (align_ == 0 || (align_ & (align_ - 1)) != 0)
            throw std::invalid_argument("align must be a power of two");
        if (count == 0) return; // degenerate: nothing to allocate
        total_size_ = stride_ * count_;
        // Single allocation for all blocks, aligned to align_.
        raw_ = static_cast<unsigned char*>(::operator new(total_size_, std::align_val_t(align_)));
        // Bookkeeping lives outside the blocks, so misaligned block sizes (e.g. 3) never
        // cause unaligned pointer accesses.
        next_.resize(count_);
        used_.assign(count_, 0);
        // Build a free list chaining blocks 0..count-1.
        for (std::size_t i = 0; i < count_; ++i) next_[i] = static_cast<std::size_t>(i) + 1;
        next_[count_ - 1] = npos;
        free_head_ = 0;
    }

    ~FixedPool() {
        if (raw_) ::operator delete(raw_, std::align_val_t(align_));
    }

    FixedPool(const FixedPool&) = delete;
    FixedPool& operator=(const FixedPool&) = delete;

    void* allocate() {
        if (free_head_ == npos) return nullptr;
        std::size_t idx = free_head_;
        free_head_ = next_[idx];
        used_[idx] = 1;
        --free_count_;
        return raw_ + idx * stride_;
    }

    void deallocate(void* p) {
        auto ptr = reinterpret_cast<std::uintptr_t>(p);
        auto base = reinterpret_cast<std::uintptr_t>(raw_);
        if (p == nullptr || count_ == 0 ||
            ptr < base || ptr >= base + total_size_)
            throw std::invalid_argument("pointer not from this pool");
        std::size_t off = static_cast<std::size_t>(ptr - base);
        if (off % stride_ != 0) throw std::invalid_argument("pointer not a block start");
        std::size_t idx = off / stride_;
        if (!used_[idx]) throw std::invalid_argument("double free");
        used_[idx] = 0;
        next_[idx] = free_head_;
        free_head_ = idx;
        ++free_count_;
    }

    std::size_t available() const { return free_count_; }

    bool owns(const void* p) const {
        if (count_ == 0 || raw_ == nullptr) return false;
        auto ptr = reinterpret_cast<std::uintptr_t>(p);
        auto base = reinterpret_cast<std::uintptr_t>(raw_);
        return ptr >= base && ptr < base + total_size_;
    }

private:
    static constexpr std::size_t npos = static_cast<std::size_t>(-1);

    static std::size_t align_up(std::size_t v, std::size_t a) {
        return (v + a - 1) & ~(a - 1);
    }

    unsigned char* raw_ = nullptr;          // start of the single backing allocation
    std::size_t block_size_ = 0;
    std::size_t align_ = 1;
    std::size_t count_ = 0;
    std::size_t stride_ = 0;                // per-block stride (block_size aligned up to align)
    std::size_t total_size_ = 0;
    std::size_t free_head_ = npos;          // head of the intrusive free list (indices)
    std::size_t free_count_ = 0;
    std::vector<std::size_t> next_;         // next_ per block; allocated only in the ctor
    std::vector<unsigned char> used_;       // allocation flags per block
};
```
