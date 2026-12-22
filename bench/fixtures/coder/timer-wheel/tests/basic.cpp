#include "timer_wheel.hpp"
#include "check.hpp"
#include <string>
#include <vector>

int main() {
    TimerWheel w(100);
    std::vector<std::string> log;
    auto rec = [&](std::string s) { return [&, s] { log.push_back(s + "@" + std::to_string(w.now())); }; };
    w.schedule(10, rec("a"));
    auto b = w.schedule(5, rec("b"));
    w.schedule(10, rec("c"));
    w.schedule(0, rec("z"));
    CHECK(w.pending() == 4);
    CHECK(w.cancel(b) && !w.cancel(b));
    w.advance(9);
    CHECK((log == std::vector<std::string>{"z@100"}));
    w.advance(1);
    CHECK((log == std::vector<std::string>{"z@100", "a@110", "c@110"}));
    CHECK(w.now() == 110 && w.pending() == 0);
    // reentrancy: a callback schedules another timer that is due within the same advance
    w.schedule(3, [&] { w.schedule(2, rec("chained")); });
    w.advance(10);
    CHECK(log.back() == "chained@115");
    return 0;
}
