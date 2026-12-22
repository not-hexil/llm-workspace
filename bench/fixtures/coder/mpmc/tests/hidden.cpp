#include "mpmc.hpp"
#include "check.hpp"
#include <atomic>
#include <string>
#include <thread>
#include <vector>

struct Counted {
    static inline std::atomic<int> live{0};
    std::string s;
    explicit Counted(std::string x) : s(std::move(x)) { live++; }
    Counted(Counted&& o) noexcept : s(std::move(o.s)) { live++; }
    Counted& operator=(Counted&& o) noexcept { s = std::move(o.s); return *this; }
    Counted(const Counted& o) : s(o.s) { live++; }
    Counted& operator=(const Counted&) = default;
    ~Counted() { live--; }
};

int main() {
    {
        MpmcQueue<Counted> q(5);
        for (int i = 0; i < 5; i++) CHECK(q.try_push(Counted(std::string(40, 'a' + i))));
        Counted c("x");
        CHECK(!q.try_push(c));
        Counted out("y");
        CHECK(q.try_pop(out) && out.s == std::string(40, 'a'));
        CHECK(q.capacity() == 5);
    }
    CHECK(Counted::live.load() == 0);  // destructor destroyed the 4 leftovers

    // capacity 1, heavy contention, wraparound many times
    MpmcQueue<int> q(1);
    std::atomic<long> got{0};
    std::vector<std::thread> ts;
    for (int p = 0; p < 3; p++)
        ts.emplace_back([&] {
            for (int i = 0; i < 20000; i++)
                while (!q.try_push(1)) std::this_thread::yield();
        });
    for (int c = 0; c < 3; c++)
        ts.emplace_back([&] {
            int v;
            while (got.load() < 60000)
                if (q.try_pop(v)) got += v; else std::this_thread::yield();
        });
    for (auto& t : ts) t.join();
    CHECK(got.load() == 60000);
    return 0;
}
