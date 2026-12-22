#include "ebr.hpp"
#include "check.hpp"
#include <atomic>
#include <thread>
#include <vector>

static std::atomic<long> deleted{0};

struct Node {
    long v;
    std::atomic<Node*> next{nullptr};
};

static void del_node(void* p) {
    delete static_cast<Node*>(p);
    deleted.fetch_add(1);
}

static void simple() {
    ebr::Domain d;
    long before = deleted.load();
    for (int i = 0; i < 10; i++) d.retire(new Node{i}, del_node);
    CHECK(d.pending() == 10);
    for (int i = 0; i < 3; i++) d.collect();
    CHECK(d.pending() == 0);
    CHECK(deleted.load() - before == 10);
}

// Treiber stack: pop reads h->next after loading h; without EBR this is a use-after-free.
static void treiber() {
    ebr::Domain d;
    std::atomic<Node*> head{nullptr};
    std::atomic<long> popped{0};
    long before = deleted.load();
    auto worker = [&](int id) {
        for (int i = 0; i < 100000; i++) {
            if (i % 2 == 0) {
                Node* n = new Node{id * 1000000L + i};
                Node* h = head.load(std::memory_order_relaxed);
                do n->next.store(h, std::memory_order_relaxed);
                while (!head.compare_exchange_weak(h, n, std::memory_order_release, std::memory_order_relaxed));
            } else {
                auto g = d.pin();
                Node* h = head.load(std::memory_order_acquire);
                while (h && !head.compare_exchange_weak(h, h->next.load(std::memory_order_relaxed),
                                                        std::memory_order_acquire, std::memory_order_acquire)) {
                }
                if (h) {
                    popped.fetch_add(1);
                    d.retire(h, del_node);
                }
            }
            if (i % 256 == 0) d.collect();
        }
    };
    std::vector<std::thread> ts;
    for (int i = 0; i < 4; i++) ts.emplace_back(worker, i);
    for (auto& t : ts) t.join();
    for (int i = 0; i < 3; i++) d.collect();
    CHECK(d.pending() == 0);
    CHECK(deleted.load() - before == popped.load());
    for (Node* n = head.load(); n;) {
        Node* nx = n->next.load();
        delete n;
        n = nx;
    }
}

int main() {
    simple();
    treiber();
    return 0;
}
