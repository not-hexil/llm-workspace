#include "list.hpp"
#include "check.hpp"
#include <vector>

struct Task {
    int id;
    ListHook hook;
};
using TaskList = IntrusiveList<Task, &Task::hook>;

static std::vector<int> ids(TaskList& l) {
    std::vector<int> v;
    for (Task& t : l) v.push_back(t.id);
    return v;
}

int main() {
    Task a{1}, b{2}, c{3};
    TaskList l;
    CHECK(l.empty());
    l.push_back(b);
    l.push_front(a);
    l.push_back(c);
    CHECK((ids(l) == std::vector<int>{1, 2, 3}));
    CHECK(l.size() == 3 && b.hook.linked());
    b.hook.unlink();
    CHECK(!b.hook.linked());
    CHECK((ids(l) == std::vector<int>{1, 3}));
    CHECK(&l.front() == &a && &l.back() == &c);
    auto it = l.end();
    --it;
    CHECK(&*it == &c);
    l.pop_front();
    CHECK(!a.hook.linked() && l.size() == 1);
    {
        Task d{4};
        l.push_back(d);
        CHECK(l.size() == 2);
    }  // d destroyed while linked
    CHECK(l.size() == 1 && &l.back() == &c);
    return 0;
}
