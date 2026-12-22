#include "small_vec.hpp"
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <string>
#include <utility>
#define CK(c) do { if (!(c)) { std::printf("FAIL line %d: %s\n", __LINE__, #c); std::exit(1); } } while (0)
static int live = 0, moves = 0;
struct P { std::string s; explicit P(int i) : s(std::to_string(i) + "-a-string-long-enough-for-the-heap") { live++; }
  P(const P& o) : s(o.s) { live++; } P(P&& o) noexcept : s(std::move(o.s)) { live++; moves++; }
  P& operator=(const P&) = default; P& operator=(P&& o) noexcept { s = std::move(o.s); moves++; return *this; } ~P() { live--; } };
struct alignas(64) Big { int v; };
template <class V> std::string all(const V& v) { std::string r; for (auto& p : v) r += p.s.substr(0, p.s.find('-')) + ","; return r; }
int main() {
  { using V = SmallVec<P, 3>; V v; CK(v.empty() && v.capacity() == 3 && !v.on_heap() && live == 0);
    for (int i = 0; i < 3; i++) CK(v.emplace_back(i).s[0] == '0' + i);
    CK(!v.on_heap() && live == 3); v.push_back(v[0]); CK(v.on_heap() && v.capacity() >= 6 && all(v) == "0,1,2,0,");
    while (v.size() < v.capacity()) v.emplace_back(7); v.emplace_back(v[1]); CK(v[v.size() - 1].s == v[1].s && v[1].s[0] == '1');
    while (v.size() < v.capacity()) v.emplace_back(8); v.push_back(std::move(v[2])); CK(v[v.size() - 1].s[0] == '2');
    while (v.size() > 5) v.pop_back(); v[2] = P(2); V c(v); CK(all(c) == all(v) && live == 10);
    moves = 0; const P* d = c.data(); V m(std::move(c)); CK(m.data() == d && moves == 0 && c.empty() && all(m) == all(v));
    c.emplace_back(9); CK(all(c) == "9," && live == 11); V& self = c; c = self; CK(all(c) == "9,"); c = std::move(self);
    c = m; CK(all(c) == all(m)); m = std::move(c); CK(all(m) == all(v) && c.empty());
    V a, b; a.emplace_back(1); a.emplace_back(2); b.emplace_back(3); b = std::move(a); CK(all(b) == "1,2," && a.empty() && !b.on_heap());
    v = b; CK(all(v) == "1,2,"); v.clear(); CK(v.empty()); b = m; CK(b.on_heap() && all(b) == all(m)); }
  CK(live == 0);
  { SmallVec<std::unique_ptr<int>, 1> u; for (int i = 0; i < 20; i++) u.push_back(std::make_unique<int>(i));
    auto w = std::move(u); CK(w.size() == 20 && *w[19] == 19 && *w[0] == 0); u = std::move(w); CK(*u[7] == 7); }
  { SmallVec<Big, 2> g; for (int i = 0; i < 40; i++) { g.push_back(Big{i}); for (auto& x : g) CK(reinterpret_cast<std::uintptr_t>(&x) % 64 == 0); }
    const auto& k = g; CK(k[39].v == 39 && k.end() - k.begin() == 40 && k.data()->v == 0); }
  std::puts("PASS");
}
