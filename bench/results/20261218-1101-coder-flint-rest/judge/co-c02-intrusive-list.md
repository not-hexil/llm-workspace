# Task co-c02-intrusive-list

## Prompt

Implement the intrusive doubly linked list in list.hpp (header-only, C++20). The contract is in the header
comment. Keep the public API; add members as needed. ./run.sh builds tests/*.cpp with ASan+UBSan.

Files given to the model (read them under bench/): fixtures/coder/intrusive-list/list.hpp, fixtures/coder/intrusive-list/tests/basic.cpp

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Sentinel/circular design so unlink needs no list pointer and is O(1)
2. Hook-to-owner conversion is well-defined (member offset handling explained) and works with non-standard-layout T
3. Destructor and move leave no dangling pointers to the old sentinel

## Answers

### Answer A

Automated tests: FAIL

```
no changed file and no fenced code block in answer
```

(no answer: empty)

File `list.hpp` as left by the model:

```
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

```
