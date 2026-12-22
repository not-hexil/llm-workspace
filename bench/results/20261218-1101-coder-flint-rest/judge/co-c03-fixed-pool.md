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

Done. Summary of the implementation in `pool.hpp` (public API unchanged, header-only, C++20):

- **Layout**: block start offsets are multiples of `align` (next start is rounded up to a multiple of `align` after each block's end), so every block is aligned to `align` even when `block_size` isn't a multiple of `align` (gaps may exist). All blocks live in one raw allocation obtained in the constructor via `posix_memalign` (alignment forced to `max(align, sizeof(void*))` because ASan requires a multiple of `sizeof(void*)`); the base is freed with `free()` in the destructor.
- **Bookkeeping** lives outside the pooled memory: `block_index_` maps block start pointers → index (O(1) lookup in `deallocate`), `in_use_` per-block state, a LIFO `free_stack_` (so `deallocate(v[10]); allocate()` returns `v[10]`), and `next_never_used_` so `allocate()` is O(1) without a scan.
- **Validation**: constructor throws `std::invalid_argument` for `block_size < 1` or non-power-of-two `align`; `deallocate` throws for null, non-block-start pointers (including interior pointers), and double free.
- **`owns(p)`**: true iff `p` lies inside one of the pool's block extents (interior offsets count, gap/outside don't).

Verification: `./run.sh` passes (ASan+UBSan), `TSAN=1 ./run.sh` passes, and additional scratch tests (block_size 1–9 × align 2–32, gaps, null/double-free/non-start deallocation, count=0, randomized allocate/deallocate stress) all pass clean under ASan+UBSan with leak detection. Tests were not modified.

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
#include <cstdlib>
#include <algorithm>
#include <stdexcept>
#include <unordered_map>
#include <vector>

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
    // Block bookkeeping lives outside the pooled memory: block starts are recorded in
    // `block_index_` (pointer -> block index) and the per-block state in `in_use_`,
    // so no misaligned access ever happens inside a block.

    std::size_t block_size_ = 0;
    std::size_t align_ = 0;
    std::size_t count_ = 0;
    void* base_ = nullptr;      // aligned base of the single pooled allocation
    std::size_t total_ = 0;     // usable span of the pooled allocation
    std::vector<std::size_t> offsets_;  // offset of each block start within the pool
    std::vector<unsigned char> in_use_; // per block: 1 if currently handed out
    std::vector<std::size_t> free_stack_; // LIFO of free block indices
    std::size_t next_never_used_ = 0; // next block index never handed out
    std::size_t used_ = 0;     // number of blocks currently handed out
    std::unordered_map<void*, std::size_t> block_index_;

    void* block_start(std::size_t i) const;
    bool block_of_offset(std::size_t offset) const;
};

FixedPool::FixedPool(std::size_t block_size, std::size_t align, std::size_t count)
    : block_size_(block_size), align_(align), count_(count) {
    if (block_size_ < 1) {
        throw std::invalid_argument("FixedPool: block_size must be >= 1");
    }
    if (align_ < 1 || (align_ & (align_ - 1)) != 0) {
        throw std::invalid_argument("FixedPool: align must be a power of two");
    }

    // Lay the blocks out consecutively in offset space, but make every block start
    // (a multiple of `align`) so each block is properly aligned.
    offsets_.reserve(count_);
    in_use_.assign(count_, 0);
    std::size_t next = 0;  // start offset of the next block; always a multiple of align
    for (std::size_t i = 0; i < count_; ++i) {
        offsets_.push_back(next);
        std::size_t end = next + block_size_;
        std::size_t rem = end % align_;
        if (rem != 0) {
            next = end + (align_ - rem);  // round up to the next multiple of align
        } else {
            next = end;
        }
    }
    if (count_ > 0) {
        total_ = offsets_.back() + block_size_;
    }

    // Reserve the lookup table first so nothing can throw after the raw memory exists.
    block_index_.reserve(count_);

    if (count_ > 0) {
        // The raw storage must be at least as aligned as `align`; ASan (and the C
        // runtime) also want an alignment that is a multiple of sizeof(void*).
        std::size_t alloc_align = align_ > sizeof(void *) ? align_ : sizeof(void *);
        void* base = nullptr;
        if (posix_memalign(&base, alloc_align, total_) != 0) {
            throw std::bad_alloc();
        }
        base_ = base;
        for (std::size_t i = 0; i < count_; ++i) {
            block_index_.emplace(block_start(i), i);
        }
    }
}

FixedPool::~FixedPool() {
    if (base_ != nullptr) {
        std::free(base_);
    }
}

void* FixedPool::allocate() {
    std::size_t idx = count_;  // "not found" sentinel
    if (!free_stack_.empty()) {
        idx = free_stack_.back();
        free_stack_.pop_back();
    } else if (next_never_used_ < count_) {
        idx = next_never_used_++;
    }
    if (idx == count_) {
        return nullptr;
    }
    if (!in_use_[idx]) {
        in_use_[idx] = 1;
        ++used_;
    }
    return block_start(idx);
}

void FixedPool::deallocate(void* p) {
    if (p == nullptr) {
        throw std::invalid_argument("FixedPool::deallocate: null pointer");
    }
    auto it = block_index_.find(p);
    if (it == block_index_.end()) {
        throw std::invalid_argument("FixedPool::deallocate: not a block start of this pool");
    }
    std::size_t i = it->second;
    if (!in_use_[i]) {
        throw std::invalid_argument("FixedPool::deallocate: block is already free");
    }
    in_use_[i] = 0;
    --used_;
    free_stack_.push_back(i);
}

std::size_t FixedPool::available() const {
    return count_ - used_;
}

bool FixedPool::owns(const void* p) const {
    if (p == nullptr || base_ == nullptr) {
        return false;
    }
    std::uintptr_t addr = reinterpret_cast<std::uintptr_t>(p);
    std::uintptr_t base = reinterpret_cast<std::uintptr_t>(base_);
    if (addr < base || addr - base >= static_cast<std::uintptr_t>(total_)) {
        return false;
    }
    std::size_t offset = static_cast<std::size_t>(addr - base);
    if (!block_of_offset(offset)) {
        return false;
    }
    return true;
}

void* FixedPool::block_start(std::size_t i) const {
    return static_cast<void*>(static_cast<unsigned char*>(base_) + offsets_[i]);
}

bool FixedPool::block_of_offset(std::size_t offset) const {
    // offsets_ is strictly increasing; find the last block start <= offset.
    auto it = std::upper_bound(offsets_.begin(), offsets_.end(), offset);
    if (it == offsets_.begin()) {
        return false;
    }
    std::size_t i = static_cast<std::size_t>(it - offsets_.begin()) - 1;
    return offset < offsets_[i] + block_size_;
}

```
