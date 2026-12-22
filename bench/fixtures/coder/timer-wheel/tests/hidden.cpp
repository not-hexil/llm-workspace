#include "timer_wheel.hpp"
#include "check.hpp"
#include <chrono>
#include <iterator>
#include <map>
#include <set>
#include <utility>
#include <vector>

using Key = std::pair<std::uint64_t, std::uint64_t>;  // (deadline, schedule sequence)

static void huge_jump() {
    TimerWheel w;
    int fired = 0;
    w.schedule(1ULL << 40, [&] { fired++; });
    w.schedule(7, [&] { fired++; });
    w.schedule((1ULL << 39) + 3, [&] { fired++; });
    auto t = std::chrono::steady_clock::now();
    w.advance(1ULL << 40);
    CHECK(fired == 3 && w.now() == (1ULL << 40));
    CHECK(std::chrono::steady_clock::now() - t < std::chrono::milliseconds(500));
}

static void random_vs_model() {
    TimerWheel w(5);
    std::set<Key> live;
    std::map<TimerWheel::Id, Key> ids;
    std::vector<Key> fired;
    std::uint64_t seq = 0, s = 7;
    auto rnd = [&](std::uint64_t n) {
        s = s * 6364136223846793005ULL + 1442695040888963407ULL;
        return (s >> 33) % n;
    };
    for (int step = 0; step < 30000; step++) {
        int op = static_cast<int>(rnd(10));
        if (op < 6) {
            std::uint64_t d = rnd(4) == 0 ? rnd(1 << 20) : rnd(300);
            Key k{w.now() + d, seq++};
            TimerWheel::Id id = w.schedule(d, [&fired, &w, k] {
                CHECK(w.now() == k.first);
                fired.push_back(k);
            });
            CHECK(id != 0 && !ids.count(id));
            live.insert(k);
            ids[id] = k;
        } else if (op < 8 && !ids.empty()) {
            auto it = ids.begin();
            std::advance(it, rnd(ids.size()));
            bool was_live = live.erase(it->second) > 0;
            CHECK(w.cancel(it->first) == was_live);
            ids.erase(it);
        } else {
            std::uint64_t t = w.now() + rnd(rnd(8) == 0 ? 5000 : 50);
            std::vector<Key> expect;
            while (!live.empty() && live.begin()->first <= t) {
                expect.push_back(*live.begin());
                live.erase(live.begin());
            }
            w.advance(t - w.now());
            CHECK(fired == expect);
            fired.clear();
            CHECK(w.pending() == live.size());
        }
    }
}

static void million_timers() {
    TimerWheel w;
    long fired = 0;
    std::uint64_t s = 99;
    auto t0 = std::chrono::steady_clock::now();
    for (int i = 0; i < 1000000; i++) {
        s = s * 6364136223846793005ULL + 1;
        w.schedule((s >> 33) % 1000000, [&] { fired++; });
    }
    for (int i = 0; i < 1000; i++) w.advance(1000);
    CHECK(fired == 1000000);
    CHECK(std::chrono::steady_clock::now() - t0 < std::chrono::seconds(10));
}

int main() {
    huge_jump();
    random_vs_model();
    million_timers();
    return 0;
}
