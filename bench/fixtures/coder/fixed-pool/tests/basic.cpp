#include "pool.hpp"
#include "check.hpp"
#include <cstdint>
#include <cstring>
#include <set>
#include <stdexcept>
#include <vector>

int main() {
    FixedPool pool(48, 16, 100);
    std::vector<void*> v;
    for (int i = 0; i < 100; i++) {
        void* p = pool.allocate();
        CHECK(p && reinterpret_cast<std::uintptr_t>(p) % 16 == 0);
        std::memset(p, i, 48);
        v.push_back(p);
    }
    CHECK(pool.allocate() == nullptr && pool.available() == 0);
    CHECK(std::set<void*>(v.begin(), v.end()).size() == 100);
    for (int i = 0; i < 100; i++) CHECK(static_cast<unsigned char*>(v[i])[47] == i);
    pool.deallocate(v[10]);
    bool threw = false;
    try {
        pool.deallocate(v[10]);
    } catch (const std::invalid_argument&) {
        threw = true;
    }
    CHECK(threw);
    CHECK(pool.available() == 1 && pool.allocate() == v[10]);
    int x;
    CHECK(!pool.owns(&x) && pool.owns(static_cast<char*>(v[0]) + 5));
    return 0;
}
