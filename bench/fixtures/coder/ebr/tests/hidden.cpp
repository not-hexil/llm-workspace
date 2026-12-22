#include "ebr.hpp"
#include "check.hpp"
#include <atomic>
#include <chrono>
#include <thread>
#include <vector>

static std::atomic<int> freed{0};
static void del_int(void* p) {
    delete static_cast<int*>(p);
    freed.fetch_add(1);
}

static void reader_blocks_reclamation() {
    ebr::Domain d;
    std::atomic<int> stage{0};
    freed = 0;
    std::thread reader([&] {
        auto g = d.pin();
        stage = 1;
        while (stage.load() != 2) std::this_thread::yield();
    });
    while (stage.load() != 1) std::this_thread::yield();
    d.retire(new int(7), del_int);
    for (int i = 0; i < 50; i++) d.collect();
    CHECK(freed.load() == 0);  // reader still pinned
    stage = 2;
    reader.join();
    for (int i = 0; i < 3; i++) d.collect();
    CHECK(freed.load() == 1);
}

static void nested_pins() {
    ebr::Domain d;
    freed = 0;
    std::atomic<int> stage{0};
    std::thread t([&] {
        auto outer = d.pin();
        {
            auto inner = d.pin();
        }  // still pinned by outer
        stage = 1;
        while (stage.load() != 2) std::this_thread::yield();
    });
    while (stage.load() != 1) std::this_thread::yield();
    d.retire(new int(1), del_int);
    for (int i = 0; i < 20; i++) d.collect();
    CHECK(freed.load() == 0);
    stage = 2;
    t.join();
    for (int i = 0; i < 3; i++) d.collect();
    CHECK(freed.load() == 1);
}

static void many_short_threads_and_two_domains() {
    freed = 0;
    ebr::Domain a, b;
    for (int round = 0; round < 300; round++) {
        std::thread t([&] {
            auto ga = a.pin();
            auto gb = b.pin();
            a.retire(new int(round), del_int);
            b.retire(new int(round), del_int);
        });
        t.join();
    }
    for (int i = 0; i < 3; i++) {
        a.collect();
        b.collect();
    }
    CHECK(freed.load() == 600);
}

static void destructor_frees_pending() {
    freed = 0;
    {
        ebr::Domain d;
        std::thread([&] {
            auto g = d.pin();
            for (int i = 0; i < 100; i++) d.retire(new int(i), del_int);
        }).join();
        CHECK(d.pending() == 100);
    }
    CHECK(freed.load() == 100);
}

int main() {
    reader_blocks_reclamation();
    nested_pins();
    many_short_threads_and_two_domains();
    destructor_frees_pending();
    return 0;
}
