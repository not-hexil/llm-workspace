#pragma once
#include <atomic>
#include <cstddef>
#include <new>
#include <utility>

template <class T>
class MpmcQueue {
    struct alignas(64) Cell {
        std::atomic<std::size_t> seq;
        alignas(T) unsigned char storage[sizeof(T)];
        T* ptr() { return std::launder(reinterpret_cast<T*>(storage)); }
    };
    std::size_t cap_;
    Cell* cells_;
    alignas(64) std::atomic<std::size_t> head_{0};  // next pop position
    alignas(64) std::atomic<std::size_t> tail_{0};  // next push position

    // Slot turn: 2*lap = free for the producer of that lap, 2*lap+1 = holds that lap's item.
    // Works for capacity 1, where plain Vyukov sequence numbers alias "full" with "free next lap".
    template <class U>
    bool push_impl(U&& v) {
        std::size_t pos = tail_.load(std::memory_order_relaxed);
        for (;;) {
            Cell& c = cells_[pos % cap_];
            std::size_t want = 2 * (pos / cap_);
            std::size_t turn = c.seq.load(std::memory_order_acquire);
            if (turn == want) {
                if (tail_.compare_exchange_weak(pos, pos + 1, std::memory_order_relaxed)) {
                    ::new (c.storage) T(std::forward<U>(v));
                    c.seq.store(want + 1, std::memory_order_release);
                    return true;
                }
            } else if (turn < want) {
                std::size_t now = tail_.load(std::memory_order_relaxed);
                if (now == pos) return false;  // previous lap's item not consumed yet: full
                pos = now;
            } else {
                pos = tail_.load(std::memory_order_relaxed);
            }
        }
    }

public:
    explicit MpmcQueue(std::size_t capacity) : cap_(capacity) {
        cells_ = static_cast<Cell*>(::operator new(sizeof(Cell) * cap_, std::align_val_t(alignof(Cell))));
        for (std::size_t i = 0; i < cap_; i++) ::new (&cells_[i].seq) std::atomic<std::size_t>(0);
    }
    ~MpmcQueue() {
        for (std::size_t pos = head_.load(); pos != tail_.load(); pos++) {
            Cell& c = cells_[pos % cap_];
            if (c.seq.load() == 2 * (pos / cap_) + 1) c.ptr()->~T();
        }
        for (std::size_t i = 0; i < cap_; i++) cells_[i].seq.~atomic();
        ::operator delete(cells_, std::align_val_t(alignof(Cell)));
    }
    MpmcQueue(const MpmcQueue&) = delete;
    MpmcQueue& operator=(const MpmcQueue&) = delete;

    bool try_push(T&& v) { return push_impl(std::move(v)); }
    bool try_push(const T& v) { return push_impl(v); }
    bool try_pop(T& out) {
        std::size_t pos = head_.load(std::memory_order_relaxed);
        for (;;) {
            Cell& c = cells_[pos % cap_];
            std::size_t want = 2 * (pos / cap_) + 1;
            std::size_t turn = c.seq.load(std::memory_order_acquire);
            if (turn == want) {
                if (head_.compare_exchange_weak(pos, pos + 1, std::memory_order_relaxed)) {
                    out = std::move(*c.ptr());
                    c.ptr()->~T();
                    c.seq.store(want + 1, std::memory_order_release);
                    return true;
                }
            } else if (turn < want) {
                std::size_t now = head_.load(std::memory_order_relaxed);
                if (now == pos) return false;  // empty
                pos = now;
            } else {
                pos = head_.load(std::memory_order_relaxed);
            }
        }
    }
    std::size_t capacity() const { return cap_; }
};
