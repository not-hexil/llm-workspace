#pragma once
#include <cstddef>
#include <memory>
#include <new>
#include <utility>
template <class T, std::size_t N>
class SmallVec {
  alignas(T) std::byte buf_[N ? N * sizeof(T) : 1];
  T* p_ = local(); std::size_t n_ = 0, c_ = N;
  T* local() { return reinterpret_cast<T*>(buf_); }
  static T* get(std::size_t c) { return static_cast<T*>(::operator new(c * sizeof(T), std::align_val_t(alignof(T)))); }
  void drop() { if (on_heap()) ::operator delete(p_, std::align_val_t(alignof(T))); p_ = local(); c_ = N; }
  void take(SmallVec& o) {
    if (o.on_heap()) { p_ = o.p_; c_ = o.c_; n_ = o.n_; o.p_ = o.local(); o.c_ = N; o.n_ = 0; }
    else { std::uninitialized_move_n(o.p_, o.n_, p_); n_ = o.n_; o.clear(); } }
 public:
  SmallVec() {}
  SmallVec(const SmallVec& o) { if (o.n_ > N) { p_ = get(o.n_); c_ = o.n_; } std::uninitialized_copy_n(o.p_, o.n_, p_); n_ = o.n_; }
  SmallVec(SmallVec&& o) noexcept { take(o); }
  SmallVec& operator=(const SmallVec& o) { if (this != &o) { SmallVec t(o); clear(); drop(); take(t); } return *this; }
  SmallVec& operator=(SmallVec&& o) noexcept { if (this != &o) { clear(); drop(); take(o); } return *this; }
  ~SmallVec() { clear(); drop(); }
  template <class... A> T& emplace_back(A&&... a) {
    if (n_ < c_) return *::new (p_ + n_++) T(std::forward<A>(a)...);
    std::size_t c = c_ ? c_ * 2 : 1; T* q = get(c); T* r = ::new (q + n_) T(std::forward<A>(a)...);
    std::uninitialized_move_n(p_, n_, q); std::destroy_n(p_, n_); drop(); p_ = q; c_ = c; n_++; return *r; }
  void push_back(const T& v) { emplace_back(v); }
  void push_back(T&& v) { emplace_back(std::move(v)); }
  void pop_back() { std::destroy_at(p_ + --n_); }
  void clear() { std::destroy_n(p_, n_); n_ = 0; }
  bool on_heap() const { return p_ != reinterpret_cast<const T*>(buf_); }
  std::size_t size() const { return n_; } std::size_t capacity() const { return c_; } bool empty() const { return !n_; }
  T* data() { return p_; } const T* data() const { return p_; }
  T& operator[](std::size_t i) { return p_[i]; } const T& operator[](std::size_t i) const { return p_[i]; }
  T* begin() { return p_; } T* end() { return p_ + n_; } const T* begin() const { return p_; } const T* end() const { return p_ + n_; }
};
