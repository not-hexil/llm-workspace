#pragma once
#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <unordered_map>
#include <utility>

// Reference: ordered map keyed by (deadline, id). O(log n) per operation, and advance() visits only due
// timers. (A hierarchical wheel is faster in practice; this is the correctness reference.)
class TimerWheel {
public:
    using Id = std::uint64_t;
    using Callback = std::function<void()>;

    explicit TimerWheel(std::uint64_t now = 0) : now_(now) {}
    Id schedule(std::uint64_t delay, Callback cb) {
        Id id = next_++;
        auto it = q_.emplace(std::make_pair(now_ + delay, id), std::move(cb)).first;
        where_[id] = it->first;
        return id;
    }
    bool cancel(Id id) {
        auto w = where_.find(id);
        if (w == where_.end()) return false;
        q_.erase(w->second);
        where_.erase(w);
        return true;
    }
    void advance(std::uint64_t ticks) {
        std::uint64_t target = now_ + ticks;
        while (!q_.empty() && q_.begin()->first.first <= target) {
            auto node = q_.extract(q_.begin());
            where_.erase(node.key().second);
            now_ = node.key().first;
            node.mapped()();
        }
        now_ = target;
    }
    std::uint64_t now() const { return now_; }
    std::size_t pending() const { return q_.size(); }

private:
    std::uint64_t now_;
    Id next_ = 1;
    std::map<std::pair<std::uint64_t, Id>, Callback> q_;
    std::unordered_map<Id, std::pair<std::uint64_t, Id>> where_;
};
