// Intrusive doubly linked list (like the Linux kernel's list_head / boost::intrusive). Header-only, C++20.
//
// Contract:
// - An element type embeds a `ListHook` member; `IntrusiveList<T, &T::hook>` links elements through it.
//   The list never allocates and never owns or deletes elements.
// - An element is in at most one list at a time (pushing a linked element is a precondition violation).
// - `ListHook::linked()` tells whether the element is in a list; `ListHook::unlink()` removes it from
//   whatever list it is in (no-op if not linked). Destroying a linked element unlinks it automatically.
// - Destroying a list unlinks all its elements (they stay alive, `linked()` becomes false).
// - Move construction transfers all elements; the source becomes empty. Copying is disabled.
// - `size()` may be O(n). `splice_back(other)` moves all of `other`'s elements to the end in O(1).
// - Iterators are bidirectional and yield `T&`; `--end()` is the last element.
// - Obtaining T& from a hook must be well-defined C++ (no UB that UBSan would flag).
#pragma once
#include <cstddef>
#include <iterator>

struct ListHook {
    ListHook() = default;
    ListHook(const ListHook&) = delete;
    ListHook& operator=(const ListHook&) = delete;
    ~ListHook();
    bool linked() const;
    void unlink();
    // add what you need
};

template <class T, ListHook T::*Hook>
class IntrusiveList {
public:
    class iterator;  // bidirectional, value_type T

    IntrusiveList();
    IntrusiveList(IntrusiveList&& other) noexcept;
    IntrusiveList(const IntrusiveList&) = delete;
    IntrusiveList& operator=(const IntrusiveList&) = delete;
    ~IntrusiveList();

    bool empty() const;
    std::size_t size() const;
    void push_front(T& x);
    void push_back(T& x);
    T& front();
    T& back();
    void pop_front();
    void pop_back();
    void splice_back(IntrusiveList& other);
    iterator begin();
    iterator end();
};
