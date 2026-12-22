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

Done. The fixed-size block pool is implemented in `pool.hpp` and all tests pass.

**Implementation** (header-only, `/work/pool.hpp`):
- One raw `::operator new` allocation in the constructor (`stride * count` bytes of blocks, plus `align` bytes of slack so the block base can be aligned up to the requested `align`).
- `stride` rounds `block_size` up to a multiple of `align`, so every block start is `align`-aligned even for odd sizes like 3.
- O(1) bookkeeping lives outside the blocks: a reserved `std::vector<std::size_t>` free-index stack + `std::vector<bool>` free flags (reserved/sized at construction, never reallocated, so no general-purpose allocation after the constructor and no misaligned writes into free blocks).
- `allocate()` pops the free stack; `deallocate(p)` validates null/out-of-range/not-a-block-start/double-free by integer arithmetic on the block region and pushes back; `available()` = free-stack size; `owns(p)` = pointer lies in the reserved region. Destructor releases the single allocation.
- Constructor rejects `block_size < 1` and non-power-of-two `align` (`std::invalid_argument`), and throws `std::bad_alloc` on overflow/allocation failure.

**Verification**: `./run.sh` (ASan+UBSan) and `TSAN=1 ./run.sh` both pass; additionally checked odd block sizes, `align > block_size`, `count == 0`, `align == 1`, large alignment (4096), invalid constructor args, double free, interior/stack/null `deallocate`, and `owns` behavior — all clean.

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
#include <limits>
#include <new>
#include <stdexcept>
#include <vector>

class FixedPool {
public:
    FixedPool(std::size_t block_size, std::size_t align, std::size_t count)
        : count_(count) {
        if (block_size < 1) {
            throw std::invalid_argument("FixedPool: block_size must be >= 1");
        }
        if (align < 1 || (align & (align - 1)) != 0) {
            throw std::invalid_argument("FixedPool: align must be a power of two");
        }
        if (block_size > std::numeric_limits<std::size_t>::max() - (align - 1)) {
            throw std::bad_alloc();
        }
        // Round the block stride up to a multiple of `align` so every block can be align-aligned.
        stride_ = (block_size + align - 1) / align * align;
        if (count_ != 0 && stride_ > std::numeric_limits<std::size_t>::max() / count_) {
            throw std::bad_alloc();
        }
        total_ = stride_ * count_;

        if (total_ > 0) {
            if (total_ > std::numeric_limits<std::size_t>::max() - align) {
                throw std::bad_alloc();
            }
            raw_size_ = total_ + align;
            raw_ = ::operator new(raw_size_);
            auto mask = static_cast<std::uintptr_t>(align - 1);
            base_ = reinterpret_cast<char*>(
                (reinterpret_cast<std::uintptr_t>(raw_) + mask) & ~mask);
        }

        // Bookkeeping lives outside the blocks; size it once here and never allocate afterwards.
        free_flags_.assign(count_, true);
        free_stack_.reserve(count_);
        for (std::size_t i = 0; i < count_; ++i) free_stack_.push_back(i);
    }

    ~FixedPool() {
        if (raw_ != nullptr) {
            ::operator delete(raw_, raw_size_);
        }
    }

    FixedPool(const FixedPool&) = delete;
    FixedPool& operator=(const FixedPool&) = delete;

    void* allocate() {
        if (free_stack_.empty()) return nullptr;
        std::size_t i = free_stack_.back();
        free_stack_.pop_back();
        free_flags_[i] = false;
        return base_ + i * stride_;
    }

    void deallocate(void* p) {
        if (p == nullptr) {
            throw std::invalid_argument("FixedPool::deallocate: null pointer");
        }
        if (total_ == 0) {
            throw std::invalid_argument("FixedPool::deallocate: not a pool block");
        }
        std::uintptr_t pv = reinterpret_cast<std::uintptr_t>(p);
        std::uintptr_t bv = reinterpret_cast<std::uintptr_t>(base_);
        if (pv < bv || pv >= bv + total_) {
            throw std::invalid_argument("FixedPool::deallocate: not a block of this pool");
        }
        std::size_t offset = pv - bv;
        if (offset % stride_ != 0) {
            throw std::invalid_argument("FixedPool::deallocate: not a block start");
        }
        std::size_t i = offset / stride_;
        if (free_flags_[i]) {
            throw std::invalid_argument("FixedPool::deallocate: block already free");
        }
        free_flags_[i] = true;
        free_stack_.push_back(i);
    }

    std::size_t available() const {
        return free_stack_.size();
    }

    bool owns(const void* p) const {
        if (p == nullptr || total_ == 0) return false;
        std::uintptr_t pv = reinterpret_cast<std::uintptr_t>(p);
        std::uintptr_t bv = reinterpret_cast<std::uintptr_t>(base_);
        return pv >= bv && pv - bv < total_;
    }

private:
    std::size_t count_;
    std::size_t stride_ = 0;   // aligned stride between consecutive block starts
    std::size_t total_ = 0;    // count_ * stride_
    char* base_ = nullptr;     // first aligned block start
    void* raw_ = nullptr;      // original allocation (base_ may differ from raw_)
    std::size_t raw_size_ = 0;
    std::vector<bool> free_flags_;
    std::vector<std::size_t> free_stack_;  // free block indices, top = back
};

```

### Answer B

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

### Answer C

Automated tests: PASS

```
== basic (asan+ubsan)
== hidden (asan+ubsan)
PASS

```

Done. `pool.hpp` now implements the fixed-size block pool; `./run.sh` passes (ASan+UBSan and TSan), plus I verified edge cases (block_size=3/align=16, block_size=1, count=0) under sanitizers.

Key design decisions:
- **Single allocation** in the constructor via over-aligned `::operator new(total, align_val_t(align))`, released in the destructor. No allocation after construction.
- **Stride rounding**: blocks are laid out at `base + i*stride` where `stride = round_up(block_size, align)`, so *every* block start is `align`-aligned even when `block_size` isn't a multiple of `align` (e.g. block_size=3, align=16).
- **Bookkeeping kept outside the blocks** (per the UBSan/misalignment warning): a `free_stack_` of block indices (O(1) allocate/deallocate) and a separate `in_use_` flag array for O(1) double-free detection — nothing is written into block memory, so no misaligned accesses.
- **`deallocate` validation** is O(1): null check, range check against `[base, base+total)`, block-start check via `off % stride == 0`, then double-free check via the flag — each throwing `std::invalid_argument`.
- Overflow guards on `stride` and `total` (throw `bad_alloc`), and cleanup on constructor failure.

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
    std::size_t available() const { return free_top_; }
    bool owns(const void* p) const {
        std::uintptr_t u = reinterpret_cast<std::uintptr_t>(p);
        std::uintptr_t b = reinterpret_cast<std::uintptr_t>(base_);
        return u >= b && u < b + total_;
    }

private:
    unsigned char* base_ = nullptr;
    std::size_t block_size_ = 0;
    std::size_t align_ = 0;
    std::size_t stride_ = 0;   // round_up(block_size, align) so every block start is aligned
    std::size_t count_ = 0;
    std::size_t total_ = 0;    // count_ * stride_
    std::size_t* free_stack_ = nullptr; // stack of free block indices
    std::size_t free_top_ = 0;
    unsigned char* in_use_ = nullptr;    // per-block in-use flag (bookkeeping kept OUT of blocks)
};

inline FixedPool::FixedPool(std::size_t block_size, std::size_t align, std::size_t count)
    : block_size_(block_size), align_(align), count_(count) {
    if (block_size == 0) throw std::invalid_argument("block_size must be >= 1");
    if (align == 0 || (align & (align - 1)) != 0) throw std::invalid_argument("align must be a power of two");

    // stride must be a multiple of align so every block start inherits base's alignment.
    if (block_size > SIZE_MAX - (align - 1)) throw std::bad_alloc();
    stride_ = (block_size + (align - 1)) & ~(align - 1);

    if (count != 0 && stride_ > SIZE_MAX / count) throw std::bad_alloc();
    total_ = count * stride_;

    const std::size_t cap = count ? count : 1;
    in_use_ = new unsigned char[cap]();
    free_stack_ = new std::size_t[cap];
    for (std::size_t i = 0; i < count; ++i) free_stack_[i] = i;
    free_top_ = count;

    if (total_ == 0) { base_ = nullptr; return; }
    try {
        base_ = static_cast<unsigned char*>(::operator new(total_, std::align_val_t(align)));
    } catch (...) {
        delete[] in_use_;
        delete[] free_stack_;
        in_use_ = nullptr;
        free_stack_ = nullptr;
        throw;
    }
}

inline FixedPool::~FixedPool() {
    if (base_) ::operator delete(base_, std::align_val_t(align_));
    delete[] in_use_;
    delete[] free_stack_;
}

inline void* FixedPool::allocate() {
    if (free_top_ == 0) return nullptr;
    std::size_t idx = free_stack_[--free_top_];
    in_use_[idx] = 1;
    return base_ + idx * stride_;
}

inline void FixedPool::deallocate(void* p) {
    if (p == nullptr) throw std::invalid_argument("deallocate: null pointer");
    std::uintptr_t u = reinterpret_cast<std::uintptr_t>(p);
    std::uintptr_t b = reinterpret_cast<std::uintptr_t>(base_);
    if (total_ == 0 || u < b || u >= b + total_) throw std::invalid_argument("deallocate: not a block of this pool");
    std::size_t off = static_cast<std::size_t>(u - b);
    if (off % stride_ != 0) throw std::invalid_argument("deallocate: not a block start");
    std::size_t idx = off / stride_;
    if (idx >= count_) throw std::invalid_argument("deallocate: not a block of this pool");
    if (in_use_[idx] == 0) throw std::invalid_argument("deallocate: double free");
    in_use_[idx] = 0;
    free_stack_[free_top_++] = idx;
}
```

### Answer D

Automated tests: PASS

```
== basic (asan+ubsan)
== hidden (asan+ubsan)
PASS

```

Done. `pool.hpp` implements the fixed-size block pool, header-only C++20, keeping the public API:

- Constructor validates `block_size >= 1` and `align` is a power of two, computes the stride (round `block_size` up to the alignment), then performs one aligned allocation of `stride * count` bytes for all blocks.
- `allocate()` pops a free-block index (LIFO), marks it in use, and returns the block start — O(1).
- `deallocate(p)` null-checks, range/block-start checks (unsigned pointer arithmetic to avoid implementation-defined casts), and a "not already free" check; throws `std::invalid_argument` otherwise — O(1).
- `available()` returns the free-list size; `owns(p)` verifies `p` is within the block data region (offset < `block_size`, so padding gaps don't count) without dereferencing — never writes to blocks, so no alignment issues.
- Bookkeeping (`state_`, `free_stack_`) lives in constructor-allocated vectors, keeping all allocation out of the runtime path; destructor releases the one block buffer.
- Overflow-checked stride and `total_` computations (including a zero-count pool).

`./run.sh` builds `tests/basic.cpp` with ASan+UBSan and passes. I also ran a scratch edge-case test (odd block sizes, padding, null/garbage pointers, double free, `count == 0`, invalid args) — all clean. Scratch test was kept in `/tmp`, not the repo; tests were not modified.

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
#include <limits>
#include <memory>
#include <stdexcept>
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
    std::size_t block_size_;
    std::size_t align_;
    std::size_t count_;
    std::size_t stride_;
    std::size_t total_;
    unsigned char* base_;
    std::vector<std::uint8_t> state_;   // 0 = free, 1 = in use
    std::vector<std::size_t> free_stack_; // free block indices, LIFO

    void check_pointer(const void* p, std::size_t* idx_out, std::size_t* offset_out) const;
};

inline FixedPool::FixedPool(std::size_t block_size, std::size_t align, std::size_t count)
    : block_size_(block_size), align_(align), count_(count), state_(count, 0), free_stack_() {
    if (block_size < 1) {
        throw std::invalid_argument("FixedPool: block_size must be >= 1");
    }
    if (align < 1 || (align & (align - 1)) != 0) {
        throw std::invalid_argument("FixedPool: align must be a power of two");
    }
    const std::size_t max_size = std::numeric_limits<std::size_t>::max();
    std::size_t inner = (block_size - 1) / align + 1;
    if (inner > max_size / align) {
        throw std::invalid_argument("FixedPool: block_size overflow");
    }
    stride_ = inner * align;
    if (count > max_size / stride_) {
        throw std::invalid_argument("FixedPool: count overflow");
    }
    total_ = stride_ * count;
    base_ = total_ == 0
        ? nullptr
        : static_cast<unsigned char*>(::operator new(total_, std::align_val_t(align)));
    free_stack_.reserve(count);
    for (std::size_t i = count; i > 0; --i) {
        free_stack_.push_back(i - 1);
    }
}

inline FixedPool::~FixedPool() {
    if (base_ != nullptr) {
        ::operator delete(base_, std::align_val_t(align_));
    }
}


inline void* FixedPool::allocate() {
    if (free_stack_.empty()) {
        return nullptr;
    }
    const std::size_t idx = free_stack_.back();
    free_stack_.pop_back();
    state_[idx] = 1;
    return base_ + idx * stride_;
}

inline void FixedPool::deallocate(void* p) {
    if (p == nullptr) {
        throw std::invalid_argument("FixedPool::deallocate: null pointer");
    }
    std::size_t idx, offset;
    check_pointer(p, &idx, &offset);
    if (offset != 0) {
        throw std::invalid_argument("FixedPool::deallocate: not a block start");
    }
    if (state_[idx] != 1) {
        throw std::invalid_argument("FixedPool::deallocate: block is already free");
    }
    state_[idx] = 0;
    free_stack_.push_back(idx);
}

inline std::size_t FixedPool::available() const {
    return free_stack_.size();
}

inline bool FixedPool::owns(const void* p) const {
    if (p == nullptr) {
        return false;
    }
    const std::uintptr_t p_int = reinterpret_cast<std::uintptr_t>(p);
    const std::uintptr_t base_int = reinterpret_cast<std::uintptr_t>(base_);
    if (p_int < base_int) {
        return false;
    }
    const std::size_t d = p_int - base_int;
    if (d >= total_) {
        return false;
    }
    return d % stride_ < block_size_;
}

inline void FixedPool::check_pointer(const void* p, std::size_t* idx_out, std::size_t* offset_out) const {
    const std::uintptr_t p_int = reinterpret_cast<std::uintptr_t>(p);
    const std::uintptr_t base_int = reinterpret_cast<std::uintptr_t>(base_);
    if (p_int < base_int) {
        throw std::invalid_argument("FixedPool: pointer not in this pool's range");
    }
    const std::size_t d = p_int - base_int;
    if (d >= total_) {
        throw std::invalid_argument("FixedPool: pointer not in this pool's range");
    }
    *idx_out = d / stride_;
    *offset_out = d % stride_;
}

```

### Answer E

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

### Answer F

Automated tests: PASS

```
== basic (asan+ubsan)
== hidden (asan+ubsan)
PASS

```

Done. I implemented the fixed-size block pool in `pool.hpp` and the test suite passes clean under ASan+UBSan.

## Implementation summary

`pool.hpp` is header-only C++20. The public API (`FixedPool`, `allocate`, `deallocate`, `available`, `owns`) is unchanged; bookkeeping is added privately.

**Layout:**
- Each block occupies a `stride_ = round_up(block_size, align)` slot, so every block start is `align`-aligned even when `block_size` isn't a multiple of `align` (the extra bytes are just padding gaps, not usable).
- All memory is obtained once in the constructor via `::operator new(total_, std::align_val_t(align))` (`total_ = count * stride`), and released in the destructor — no allocations afterward.

**Bookkeeping (kept in separate `std::vector`s, never inside the free blocks — so no misaligned reads under UBSan):**
- `next_`: singly-linked free list stored by block index (O(1) alloc/free, LIFO).
- `inuse_`: per-block flag used to detect double frees / frees of already-free blocks.

**Semantics:**
- `allocate()`: pops the head of the free list; returns `nullptr` when empty.
- `deallocate(p)`: validates `p` is non-null, inside the pool, and exactly on a block boundary (`off % stride_ == 0`), and currently in use — throwing `std::invalid_argument` otherwise. O(1).
- `owns(p)`: true iff `p` lands within any block's `block_size` region (gap bytes and out-of-range pointers return false).
- Non-copyable; `available()` returns the free count.

The `tests/basic.cpp` build/run passes (`== basic (asan+ubsan) / PASS / PASS`), and it compiles cleanly under `-Wall -Wextra` with no warnings.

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
#include <stdexcept>
#include <vector>

#include <new>

class FixedPool {
public:
    FixedPool(std::size_t block_size, std::size_t align, std::size_t count)
        : align_(align),
          block_size_(block_size),
          stride_(round_up(block_size, align)),
          count_(count),
          available_(count) {
        if (stride_ == 0) {
            throw std::invalid_argument("FixedPool: overflow in stride computation");
        }
        total_ = count_ * stride_;

        data_ = static_cast<unsigned char*>(
            ::operator new(total_, std::align_val_t(align)));

        next_.assign(count_, kUnused);
        inuse_.assign(count_, 0);
        for (std::size_t i = 0; i < count_; ++i) {
            next_[i] = (i + 1 == count_) ? kUnused : (i + 1);
        }
        head_ = (count_ == 0) ? kUnused : 0;
    }

    ~FixedPool() {
        ::operator delete(data_, total_, std::align_val_t(align_));
    }

    void* allocate() {
        if (head_ == kUnused) {
            return nullptr;
        }
        std::size_t idx = head_;
        head_ = next_[idx];
        inuse_[idx] = 1;
        --available_;
        return block_at(idx);
    }

    void deallocate(void* p) {
        if (p == nullptr) {
            throw std::invalid_argument("FixedPool::deallocate: null pointer");
        }
        unsigned char* bp = static_cast<unsigned char*>(p);
        if (bp < data_ || bp >= data_ + total_) {
            throw std::invalid_argument("FixedPool::deallocate: pointer outside pool");
        }
        std::size_t off = static_cast<std::size_t>(bp - data_);
        if (off % stride_ != 0) {
            throw std::invalid_argument("FixedPool::deallocate: pointer not at block start");
        }
        std::size_t idx = off / stride_;
        if (!inuse_[idx]) {
            throw std::invalid_argument("FixedPool::deallocate: already free (double free)");
        }
        inuse_[idx] = 0;
        next_[idx] = head_;
        head_ = idx;
        ++available_;
    }

    std::size_t available() const {
        return available_;
    }

    bool owns(const void* p) const {
        unsigned char* bp = const_cast<unsigned char*>(static_cast<const unsigned char*>(p));
        if (bp < data_ || bp >= data_ + total_) {
            return false;
        }
        std::size_t off = static_cast<std::size_t>(bp - data_);
        std::size_t within = off % stride_;
        return within < block_size_;
    }

private:
    static constexpr std::size_t kUnused = static_cast<std::size_t>(-1);

    static std::size_t round_up(std::size_t v, std::size_t align) {
        if (align == 0) {
            return v;
        }
        std::size_t m = align - 1;
        return (v + m) & ~m;
    }

    void* block_at(std::size_t idx) const {
        return data_ + idx * stride_;
    }

    unsigned char* data_ = nullptr;
    std::size_t align_ = 1;
    std::size_t block_size_ = 0;
    std::size_t stride_ = 0;
    std::size_t total_ = 0;
    std::size_t count_ = 0;
    std::size_t available_ = 0;
    std::size_t head_ = kUnused;
    std::vector<std::size_t> next_;
    std::vector<std::uint8_t> inuse_;
};

```
