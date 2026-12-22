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
    // add what you need
};
