#pragma once
#include <cstddef>
#include <cstdint>
#include <new>
#include <stdexcept>
#include <vector>

class FixedPool {
    std::size_t stride_, count_, align_;
    std::byte* mem_;
    std::vector<std::uint32_t> free_;  // stack of free block indices
    std::vector<bool> used_;

public:
    FixedPool(std::size_t block_size, std::size_t align, std::size_t count)
        : stride_((block_size + align - 1) / align * align), count_(count), align_(align) {
        mem_ = static_cast<std::byte*>(::operator new(stride_ * count, std::align_val_t(align)));
        free_.reserve(count);
        for (std::size_t i = count; i-- > 0;) free_.push_back(static_cast<std::uint32_t>(i));
        used_.assign(count, false);
    }
    ~FixedPool() { ::operator delete(mem_, std::align_val_t(align_)); }
    FixedPool(const FixedPool&) = delete;
    FixedPool& operator=(const FixedPool&) = delete;

    void* allocate() {
        if (free_.empty()) return nullptr;
        std::uint32_t i = free_.back();
        free_.pop_back();
        used_[i] = true;
        return mem_ + i * stride_;
    }
    void deallocate(void* p) {
        if (!p || !owns(p)) throw std::invalid_argument("not from this pool");
        std::size_t off = static_cast<std::size_t>(static_cast<std::byte*>(p) - mem_);
        if (off % stride_) throw std::invalid_argument("not a block start");
        std::size_t i = off / stride_;
        if (!used_[i]) throw std::invalid_argument("double free");
        used_[i] = false;
        free_.push_back(static_cast<std::uint32_t>(i));
    }
    std::size_t available() const { return free_.size(); }
    bool owns(const void* p) const {
        auto a = reinterpret_cast<std::uintptr_t>(p), b = reinterpret_cast<std::uintptr_t>(mem_);
        return a >= b && a < b + stride_ * count_;
    }
};
