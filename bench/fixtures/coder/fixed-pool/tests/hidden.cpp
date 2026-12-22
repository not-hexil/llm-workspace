#include "pool.hpp"
#include "check.hpp"
#include <cstdint>
#include <cstring>
#include <stdexcept>
#include <vector>

template <class F>
static bool throws(F f) {
    try {
        f();
    } catch (const std::invalid_argument&) {
        return true;
    }
    return false;
}

static void odd_sizes() {
    for (std::size_t bs : {1u, 3u, 5u, 7u, 13u}) {
        FixedPool pool(bs, 1, 1000);
        std::vector<void*> v;
        while (void* p = pool.allocate()) {
            std::memset(p, 0xab, bs);
            v.push_back(p);
        }
        CHECK(v.size() == 1000);
        for (std::size_t i = 0; i < v.size(); i += 2) pool.deallocate(v[i]);
        for (std::size_t i = 0; i < v.size(); i += 2) CHECK(pool.allocate() != nullptr);
        CHECK(pool.available() == 0);
    }
}

static void bad_pointers() {
    FixedPool pool(32, 8, 10);
    void* p = pool.allocate();
    CHECK(throws([&] { pool.deallocate(nullptr); }));
    CHECK(throws([&] { pool.deallocate(static_cast<char*>(p) + 1); }));  // inside, not a block start
    int local;
    CHECK(throws([&] { pool.deallocate(&local); }));
    void* never = nullptr;
    for (int i = 0; i < 9; i++) never = pool.allocate();
    pool.deallocate(never);
    CHECK(throws([&] { pool.deallocate(never); }));
    CHECK(pool.available() == 1);
}

static void big_alignment() {
    FixedPool pool(100, 4096, 5);
    for (int i = 0; i < 5; i++) CHECK(reinterpret_cast<std::uintptr_t>(pool.allocate()) % 4096 == 0);
}

static void churn() {
    FixedPool pool(24, 8, 64);
    std::vector<void*> live;
    std::uint64_t s = 42;
    for (int i = 0; i < 200000; i++) {
        s = s * 6364136223846793005ULL + 1;
        if (!live.empty() && (s >> 60) < 7) {
            std::size_t k = (s >> 20) % live.size();
            pool.deallocate(live[k]);
            live[k] = live.back();
            live.pop_back();
        } else if (void* p = pool.allocate()) {
            live.push_back(p);
        }
        CHECK(pool.available() + live.size() == 64);
    }
}

int main() {
    odd_sizes();
    bad_pointers();
    big_alignment();
    churn();
    return 0;
}
