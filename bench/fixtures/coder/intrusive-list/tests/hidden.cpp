#include "list.hpp"
#include "check.hpp"
#include <memory>
#include <vector>

struct Base {
    virtual ~Base() = default;
    double pad[3];
};
struct Item : Base {
    int id;
    ListHook a;
    ListHook b;  // two hooks: an item can be in two different lists
    explicit Item(int i) : id(i) {}
};
using ListA = IntrusiveList<Item, &Item::a>;
using ListB = IntrusiveList<Item, &Item::b>;

template <class L>
static std::vector<int> ids(L& l) {
    std::vector<int> v;
    for (auto& x : l) v.push_back(x.id);
    return v;
}

int main() {
    std::vector<std::unique_ptr<Item>> items;
    for (int i = 0; i < 6; i++) items.push_back(std::make_unique<Item>(i));
    ListA la;
    ListB lb;
    for (auto& p : items) la.push_back(*p);
    for (int i = 5; i >= 0; i -= 2) lb.push_back(*items[i]);
    CHECK((ids(la) == std::vector<int>{0, 1, 2, 3, 4, 5}));
    CHECK((ids(lb) == std::vector<int>{5, 3, 1}));
    items[3].reset();  // destroyed while in both lists
    CHECK((ids(la) == std::vector<int>{0, 1, 2, 4, 5}));
    CHECK((ids(lb) == std::vector<int>{5, 1}));

    // reverse iteration
    std::vector<int> rev;
    for (auto it = la.end(); it != la.begin();) rev.push_back((--it)->id);
    CHECK((rev == std::vector<int>{5, 4, 2, 1, 0}));

    // move construction
    ListA moved(std::move(la));
    CHECK(la.empty() && moved.size() == 5);
    moved.pop_back();
    CHECK(!items[5]->a.linked());

    // splice
    ListA other;
    other.push_back(*items[5]);
    moved.splice_back(other);
    CHECK(other.empty() && moved.back().id == 5);
    CHECK((ids(moved) == std::vector<int>{0, 1, 2, 4, 5}));

    // destroying a list unlinks everything
    {
        ListB tmp(std::move(lb));
        CHECK(lb.empty());
    }
    CHECK(!items[5]->b.linked() && !items[1]->b.linked());
    for (int i = 0; i < 100000; i++) {
        ListB x;
        x.push_back(*items[0]);
        x.push_front(*items[1]);
        x.pop_back();
        CHECK(x.size() == 1);
    }
    CHECK(!items[0]->b.linked() && !items[1]->b.linked());
    return 0;
}
