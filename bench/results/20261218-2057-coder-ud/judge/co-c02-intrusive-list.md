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

Automated tests: PASS

```
== basic (asan+ubsan)
tests/basic.cpp: In function ‘int main()’:
tests/basic.cpp:18:13: warning: missing initializer for member ‘Task::hook’ [-Wmissing-field-initializers]
   18 |     Task a{1}, b{2}, c{3};
      |             ^
tests/basic.cpp:18:19: warning: missing initializer for member ‘Task::hook’ [-Wmissing-field-initializers]
   18 |     Task a{1}, b{2}, c{3};
      |                   ^
tests/basic.cpp:18:25: warning: missing initializer for member ‘Task::hook’ [-Wmissing-field-initializers]
   18 |     Task a{1}, b{2}, c{3};
      |                         ^
tests/basic.cpp:36:17: warning: missing initializer for member ‘Task::hook’ [-Wmissing-field-initializers]
   36 |         Task d{4};
      |                 ^
== hidden (asan+ubsan)
PASS

```

Done. The intrusive doubly linked list is implemented in `list.hpp` and all tests pass under ASan+UBSan (and TSan).

## Summary

**Design** (circular doubly-linked list with an embedded sentinel):

- **`ListHook`** carries the linkage state: `next_`/`prev_` (null when unlinked) plus an `owner_` back-pointer to the containing object. `linked()` is `next_ != nullptr`; `unlink()` patches the neighbors and clears itself (no-op if unlinked). Its destructor auto-unlinks a still-linked element.
- **Recovering `T&` from a hook** — the contract's UBSan concern — is done via the `owner_` back-pointer (`static_cast<void*>(&x)` on push, `static_cast<T*>(owner_)` in the iterator). This is fully well-defined for *any* element layout, unlike `offsetof`/pointer casts which require standard-layout types.
- **`IntrusiveList<T, &T::hook>`** uses a private sentinel `ListHook head_` so `--end()` yields the last element and empty-list handling is uniform. No allocation, no ownership.
- **Lifecycle**: element destruction auto-unlinks; the list destructor unlinks all elements (leaving them alive, `linked()==false`) and then detaches the sentinel so its own `~ListHook` is a no-op.
- **Move construction** transfers elements by re-anchoring the boundary hooks onto the new sentinel; copy is deleted. **`splice_back`** is O(1) (constant pointer surgery). **`size()`** is O(n) by traversal, as allowed.
- **Iterators** are proper bidirectional iterators (`value_type`, `difference_type`, `iterator_category`, etc.) yielding `T&`, supporting range-for.

**Bug caught & fixed during testing:** my first move-constructor used `empty()` after copying the source's pointers, which mis-detected an *empty* source and corrupted the destination (UBSan flagged a null-pointer access). Fixed by branching on `other.empty()` while the source is still intact.

`tests/` was left untouched; the only files changed are `list.hpp`.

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

    // True iff this hook is currently spliced into a list.
    bool linked() const { return next_ != nullptr; }

    // Remove this hook from the list it belongs to. No-op if not linked.
    void unlink();

    // --- linkage state (owned/maintained by IntrusiveList) ---
    ListHook* next_ = nullptr;   // next hook, or the list sentinel; null when unlinked
    ListHook* prev_ = nullptr;   // previous hook, or the list sentinel; null when unlinked
    void* owner_ = nullptr;      // pointer to the containing object (set on push), used to recover T&
};

inline ListHook::~ListHook() {
    if (linked()) unlink();
}

inline void ListHook::unlink() {
    if (!linked()) return;
    prev_->next_ = next_;
    next_->prev_ = prev_;
    next_ = nullptr;
    prev_ = nullptr;
}

template <class T, ListHook T::*Hook>
class IntrusiveList {
public:
    class iterator {
    public:
        using value_type = T;
        using difference_type = std::ptrdiff_t;
        using pointer = T*;
        using reference = T&;
        using iterator_category = std::bidirectional_iterator_tag;

        iterator() = default;
        explicit iterator(ListHook* p) : cur_(p) {}

        reference operator*() const { return *static_cast<T*>(cur_->owner_); }
        pointer operator->() const { return &**this; }

        iterator& operator++() { cur_ = cur_->next_; return *this; }
        iterator operator++(int) { iterator tmp(*this); ++(*this); return tmp; }
        iterator& operator--() { cur_ = cur_->prev_; return *this; }
        iterator operator--(int) { iterator tmp(*this); --(*this); return tmp; }

        bool operator==(const iterator& o) const { return cur_ == o.cur_; }
        bool operator!=(const iterator& o) const { return cur_ != o.cur_; }

    private:
        ListHook* cur_ = nullptr;
    };

    IntrusiveList() { head_.next_ = head_.prev_ = &head_; }

    IntrusiveList(IntrusiveList&& other) noexcept {
        if (other.empty()) {
            head_.next_ = head_.prev_ = &head_;
        } else {
            head_.next_ = other.head_.next_;
            head_.prev_ = other.head_.prev_;
            // Re-anchor the boundary hooks onto the new sentinel.
            head_.next_->prev_ = &head_;
            head_.prev_->next_ = &head_;
        }
        other.head_.next_ = other.head_.prev_ = &other.head_;
    }

    IntrusiveList(const IntrusiveList&) = delete;
    IntrusiveList& operator=(const IntrusiveList&) = delete;

    ~IntrusiveList() {
        // Unlink every element so they survive and report linked() == false.
        for (ListHook* cur = head_.next_; cur != &head_;) {
            ListHook* nxt = cur->next_;
            cur->next_ = nullptr;
            cur->prev_ = nullptr;
            cur = nxt;
        }
        // Detach the sentinel so its own ~ListHook() is a no-op.
        head_.next_ = head_.prev_ = nullptr;
    }

    bool empty() const { return head_.next_ == &head_; }

    std::size_t size() const {
        std::size_t n = 0;
        for (const ListHook* cur = head_.next_; cur != &head_; cur = cur->next_) ++n;
        return n;
    }

    void push_front(T& x) {
        ListHook& h = x.*Hook;  // precondition: !h.linked()
        ListHook* first = head_.next_;
        h.owner_ = static_cast<void*>(&x);
        h.prev_ = &head_;
        h.next_ = first;
        first->prev_ = &h;
        head_.next_ = &h;
    }

    void push_back(T& x) {
        ListHook& h = x.*Hook;  // precondition: !h.linked()
        ListHook* last = head_.prev_;
        h.owner_ = static_cast<void*>(&x);
        h.prev_ = last;
        h.next_ = &head_;
        last->next_ = &h;
        head_.prev_ = &h;
    }

    T& front() { return *static_cast<T*>(head_.next_->owner_); }  // precondition: !empty()
    T& back() { return *static_cast<T*>(head_.prev_->owner_); }   // precondition: !empty()

    void pop_front() {  // precondition: !empty()
        ListHook* first = head_.next_;
        first->unlink();
    }

    void pop_back() {  // precondition: !empty()
        ListHook* last = head_.prev_;
        last->unlink();
    }

    // Move all of `other`'s elements to the end of this list, in O(1).
    void splice_back(IntrusiveList& other) {
        if (this == &other || other.empty()) return;
        ListHook* my_last = head_.prev_;
        ListHook* o_first = other.head_.next_;
        ListHook* o_last = other.head_.prev_;

        // Splice [o_first .. o_last] between my_last and this sentinel.
        my_last->next_ = o_first;
        o_first->prev_ = my_last;
        o_last->next_ = &head_;
        head_.prev_ = o_last;

        other.head_.next_ = other.head_.prev_ = &other.head_;
    }

    iterator begin() { return iterator(head_.next_); }
    iterator end() { return iterator(&head_); }

private:
    ListHook head_;  // sentinel node; never dereferenced as an element
};
```
