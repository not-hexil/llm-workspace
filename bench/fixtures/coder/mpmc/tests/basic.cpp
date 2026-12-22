#include "mpmc.hpp"
#include "check.hpp"
#include <atomic>
#include <memory>
#include <thread>
#include <vector>

int main() {
    MpmcQueue<std::unique_ptr<int>> q(3);
    CHECK(q.try_push(std::make_unique<int>(1)) && q.try_push(std::make_unique<int>(2)));
    CHECK(q.try_push(std::make_unique<int>(3)));
    auto extra = std::make_unique<int>(4);
    CHECK(!q.try_push(std::move(extra)) && extra && *extra == 4);
    std::unique_ptr<int> out;
    CHECK(q.try_pop(out) && *out == 1);

    // 4 producers x 4 consumers, per-producer order and total sum
    MpmcQueue<long> q2(64);
    constexpr long N = 50000;
    std::atomic<long> sum{0}, count{0};
    std::vector<std::thread> ts;
    for (long p = 0; p < 4; p++)
        ts.emplace_back([&, p] {
            for (long i = 0; i < N; i++)
                while (!q2.try_push(p * N + i)) std::this_thread::yield();
        });
    for (int c = 0; c < 4; c++)
        ts.emplace_back([&] {
            long last[4] = {-1, -1, -1, -1};
            long v;
            while (count.load() < 4 * N) {
                if (q2.try_pop(v)) {
                    long p = v / N;
                    CHECK(v > last[p]);
                    last[p] = v;
                    sum += v;
                    count++;
                } else {
                    std::this_thread::yield();
                }
            }
        });
    for (auto& t : ts) t.join();
    CHECK(sum.load() == (4 * N) * (4 * N - 1) / 2);
    return 0;
}
