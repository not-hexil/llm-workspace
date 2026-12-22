#pragma once
#include <algorithm>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <unordered_set>
#include <utility>
#include <vector>

namespace ebr {

class Domain {
    struct Rec {
        std::atomic<std::uint64_t> state{0};  // 0 = not pinned, else (epoch << 1) | 1
        std::atomic<bool> used{true};
        unsigned nest = 0;
        Rec* next = nullptr;
    };
    struct Item {
        void* p;
        void (*del)(void*);
        std::uint64_t epoch;
    };
    struct Local {
        std::vector<std::pair<std::uint64_t, Rec*>> recs;
        ~Local() {
            std::lock_guard l(live_mu());
            for (auto& [id, r] : recs)
                if (live().count(id)) r->used.store(false, std::memory_order_release);
        }
    };
    static std::mutex& live_mu() { static std::mutex m; return m; }
    static std::unordered_set<std::uint64_t>& live() { static std::unordered_set<std::uint64_t> s; return s; }
    static Local& local() { thread_local Local l; return l; }

    std::uint64_t id_;
    std::atomic<std::uint64_t> global_{1};
    std::atomic<Rec*> recs_{nullptr};
    mutable std::mutex mu_;
    std::vector<Item> bag_;

    Rec* my_rec() {
        auto& l = local();
        for (auto& [id, r] : l.recs)
            if (id == id_) return r;
        Rec* r = nullptr;
        for (Rec* x = recs_.load(std::memory_order_acquire); x; x = x->next) {
            bool f = false;
            if (x->used.compare_exchange_strong(f, true)) { r = x; break; }
        }
        if (!r) {
            r = new Rec;
            Rec* h = recs_.load(std::memory_order_relaxed);
            do r->next = h;
            while (!recs_.compare_exchange_weak(h, r, std::memory_order_release, std::memory_order_relaxed));
        }
        l.recs.emplace_back(id_, r);
        return r;
    }

public:
    Domain() {
        static std::atomic<std::uint64_t> next_id{1};
        id_ = next_id.fetch_add(1);
        std::lock_guard l(live_mu());
        live().insert(id_);
    }
    ~Domain() {
        {
            std::lock_guard l(live_mu());
            live().erase(id_);
        }
        auto& l = local();
        l.recs.erase(std::remove_if(l.recs.begin(), l.recs.end(), [&](auto& e) { return e.first == id_; }), l.recs.end());
        for (auto& it : bag_) it.del(it.p);
        for (Rec* x = recs_.load(); x;) {
            Rec* n = x->next;
            delete x;
            x = n;
        }
    }
    Domain(const Domain&) = delete;
    Domain& operator=(const Domain&) = delete;

    class Guard {
    public:
        Guard(Guard&& o) noexcept : rec_(std::exchange(o.rec_, nullptr)) {}
        Guard(const Guard&) = delete;
        Guard& operator=(const Guard&) = delete;
        Guard& operator=(Guard&&) = delete;
        ~Guard() {
            if (rec_ && --rec_->nest == 0) rec_->state.store(0, std::memory_order_release);
        }

    private:
        friend class Domain;
        explicit Guard(Rec* r) : rec_(r) {}
        Rec* rec_;
    };

    [[nodiscard]] Guard pin() {
        Rec* r = my_rec();
        if (r->nest++ == 0) {
            std::uint64_t e = global_.load(std::memory_order_seq_cst);
            for (;;) {
                r->state.store((e << 1) | 1, std::memory_order_seq_cst);
                std::uint64_t e2 = global_.load(std::memory_order_seq_cst);
                if (e2 == e) break;
                e = e2;
            }
        }
        return Guard(r);
    }

    void retire(void* p, void (*deleter)(void*)) {
        std::lock_guard l(mu_);
        bag_.push_back({p, deleter, global_.load(std::memory_order_seq_cst)});
    }

    std::size_t collect() {
        std::uint64_t e = global_.load(std::memory_order_seq_cst);
        bool ok = true;
        for (Rec* x = recs_.load(std::memory_order_acquire); x; x = x->next) {
            std::uint64_t s = x->state.load(std::memory_order_seq_cst);
            if ((s & 1) && (s >> 1) != e) { ok = false; break; }
        }
        if (ok) global_.compare_exchange_strong(e, e + 1, std::memory_order_seq_cst);
        std::uint64_t g = global_.load(std::memory_order_seq_cst);
        std::vector<Item> ready;
        {
            std::lock_guard l(mu_);
            auto mid = std::partition(bag_.begin(), bag_.end(), [&](const Item& it) { return it.epoch + 2 > g; });
            ready.assign(mid, bag_.end());
            bag_.erase(mid, bag_.end());
        }
        for (auto& it : ready) it.del(it.p);
        return ready.size();
    }

    std::size_t pending() const {
        std::lock_guard l(mu_);
        return bag_.size();
    }
};

}  // namespace ebr
