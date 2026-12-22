#pragma once
#include <cstddef>
#include <iterator>
#include <type_traits>

struct ListHook {
    ListHook* prev = nullptr;
    ListHook* next = nullptr;
    ListHook() = default;
    ListHook(const ListHook&) = delete;
    ListHook& operator=(const ListHook&) = delete;
    ~ListHook() { unlink(); }
    bool linked() const { return next != nullptr; }
    void unlink() {
        if (!next) return;
        prev->next = next;
        next->prev = prev;
        prev = next = nullptr;
    }
};

template <class T, ListHook T::*Hook>
class IntrusiveList {
    ListHook head_;  // sentinel: head_.next == &head_ when empty

    // Hook offset inside T, measured on the first real element pushed (no fake objects).
    static inline std::ptrdiff_t offset_ = -1;
    static void learn(T& x) {
        if (offset_ < 0) offset_ = reinterpret_cast<char*>(&(x.*Hook)) - reinterpret_cast<char*>(&x);
    }
    static T& owner(ListHook* h) { return *reinterpret_cast<T*>(reinterpret_cast<char*>(h) - offset_); }
    void init() { head_.prev = head_.next = &head_; }
    void insert_before(ListHook* pos, ListHook* h) {
        h->prev = pos->prev;
        h->next = pos;
        pos->prev->next = h;
        pos->prev = h;
    }

public:
    class iterator {
        ListHook* h_;
    public:
        using iterator_category = std::bidirectional_iterator_tag;
        using value_type = T;
        using difference_type = std::ptrdiff_t;
        using pointer = T*;
        using reference = T&;
        iterator() : h_(nullptr) {}
        explicit iterator(ListHook* h) : h_(h) {}
        T& operator*() const { return owner(h_); }
        T* operator->() const { return &owner(h_); }
        iterator& operator++() { h_ = h_->next; return *this; }
        iterator operator++(int) { auto t = *this; ++*this; return t; }
        iterator& operator--() { h_ = h_->prev; return *this; }
        iterator operator--(int) { auto t = *this; --*this; return t; }
        bool operator==(const iterator& o) const { return h_ == o.h_; }
    };

    IntrusiveList() { init(); }
    IntrusiveList(IntrusiveList&& o) noexcept {
        init();
        splice_back(o);
    }
    IntrusiveList(const IntrusiveList&) = delete;
    IntrusiveList& operator=(const IntrusiveList&) = delete;
    ~IntrusiveList() {
        while (!empty()) head_.next->unlink();
        head_.prev = head_.next = nullptr;
    }

    bool empty() const { return head_.next == &head_; }
    std::size_t size() const {
        std::size_t n = 0;
        for (ListHook* h = head_.next; h != &head_; h = h->next) n++;
        return n;
    }
    void push_front(T& x) { learn(x); insert_before(head_.next, &(x.*Hook)); }
    void push_back(T& x) { learn(x); insert_before(&head_, &(x.*Hook)); }
    T& front() { return owner(head_.next); }
    T& back() { return owner(head_.prev); }
    void pop_front() { head_.next->unlink(); }
    void pop_back() { head_.prev->unlink(); }
    void splice_back(IntrusiveList& o) {
        if (o.empty()) return;
        ListHook* first = o.head_.next;
        ListHook* last = o.head_.prev;
        o.init();
        first->prev = head_.prev;
        head_.prev->next = first;
        last->next = &head_;
        head_.prev = last;
    }
    iterator begin() { return iterator(head_.next); }
    iterator end() { return iterator(&head_); }
};
