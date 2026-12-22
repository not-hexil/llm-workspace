// SmallVec<T, N>: a vector that keeps up to N elements inside the object and uses the heap beyond that. C++20.
//  - push_back(const T&), push_back(T&&), emplace_back(args...) -> T&, pop_back(), clear(), size(), capacity(),
//    empty(), data(), operator[], begin(), end() (const and non-const). No bounds checks needed.
//  - capacity() starts at N; growth at least doubles it. on_heap() tells whether the heap is in use.
//  - T may be move-only and need not be default constructible. Raw storage holds no live T objects.
//  - push_back(v[i]) and emplace_back(v[i]) are correct even when they trigger growth.
//  - Copy and move construction and assignment work, self-assignment included. A moved-from SmallVec is empty and
//    reusable. Moving a heap-backed SmallVec takes over the buffer without moving elements.
//  - Every constructed element is destroyed exactly once. Over-aligned T is supported.
#pragma once
#include <cstddef>

template <class T, std::size_t N>
class SmallVec {
};
