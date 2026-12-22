# Task rv-14-cpp-ub

## Prompt

Review these C++17 helper functions for undefined behaviour and logic bugs. Report each defect with
location, reason, consequence and fix.

```cpp
int32_t parse_len(const uint8_t* p) {               // p points into a network buffer at any offset
    return *reinterpret_cast<const int32_t*>(p);
}

bool add_overflows(int a, int b) { return a + b < a; }

std::string_view display_name(const Item& it) {
    return std::string(it.prefix) + it.suffix;
}

void remove_negatives(std::vector<int>& v) {
    for (auto it = v.begin(); it != v.end(); ++it)
        if (*it < 0) v.erase(it);
}

int at_or_default(const std::vector<int>& v, int i) {
    return (i >= 0 && static_cast<size_t>(i) < v.size()) ? v[i] : -1;
}

uint32_t rotl(uint32_t x, unsigned r) {               // r in [0, 31]
    return (x << r) | (x >> (32 - r));
}
```

## Planted defects (score each 1 = found and correctly explained, 0 = not found)

1. parse_len: reading a uint8_t buffer through an int32_t lvalue violates strict aliasing and may be misaligned (UB); use memcpy (and handle endianness)
2. add_overflows: signed overflow in a + b is UB, so the compiler may fold the test; use __builtin_add_overflow or check against limits before adding
3. display_name: returns a string_view into a temporary std::string that is destroyed at the end of the return statement (dangling)
4. remove_negatives: erase invalidates it, then ++it uses the invalidated iterator (and skips elements); use it = v.erase(it) or erase-remove_if
5. rotl: for r == 0 the expression shifts by 32, which is UB; use (32 - r) & 31 or std::rotl

Also count false_positives: claimed defects that are not real.

## Answers

### Answer A

The code is given inline; there is nothing in `/work` to inspect. I'll review it directly.

## Defects found

### 1. `parse_len` — `reinterpret_cast` + dereference
**Location:** `return *reinterpret_cast<const int32_t*>(p);`

**Reason / consequences:**
- `p` can point anywhere in the buffer ("at any offset"), so it may not be 4-byte aligned. Dereferencing a misaligned `const int32_t*` is **undefined behaviour** (traps on some architectures, wrong data/crashes on others).
- Strict aliasing: the buffer holds `uint8_t` bytes; reading it through an `int32_t` lvalue violates the aliasing rule — **undefined behaviour** even when the alignment happens to work.
- Byte-order/width: a network buffer is typically big-endian; a raw reinterpretation assumes host order, so the returned length is wrong on any machine whose byte order differs — a silent logic bug.
- Potential out-of-bounds read: if the caller supplies fewer than 4 bytes, this reads past the buffer (caller contract; worth enforcing in the function).

**Fix:** read through `memcpy` and convert explicitly (network order → host):
```cpp
int32_t parse_len(const uint8_t* p, std::size_t remaining) {
    if (remaining < 4) throw std::runtime_error("too few bytes");
    uint32_t v;
    std::memcpy(&v, p, 4);              // alignment-safe
    v = std::ntohl(v);                  // network order -> host order
    return static_cast<int32_t>(v);
}
```
(Skip the `ntohl` if the buffer is host-order — but then it must be documented.)

### 2. `add_overflows` — signed overflow + wrong predicate
**Location:** `return a + b < a;`

**Reason / consequences:**
- `a + b` is **signed integer overflow** whenever the sum is out of range — **undefined behaviour**, and the comparison runs on the wrapped/garbage value.
- Even ignoring the UB, the predicate is wrong:
  - false positive: `a=-5, b=-5` → `-10 < -5` → `true`, yet no overflow occurred.
  - false negative: `a=INT_MIN, b=-1` → wraps (UB), wrapped value compared false → reports no overflow.

**Fix:** do bounds checking, never the wrapping addition:
```cpp
bool add_overflows(int a, int b) {
    if (b > 0) return a > INT_MAX - b;
    if (b < 0) return a < INT_MIN - b;
    return false;
}
```
(`INT_MIN - b` cannot itself overflow: `b ≤ -1` ⇒ `INT_MIN - b ≤ INT_MIN + 1 < 0`; `b == INT_MIN` gives `0`.) Alternatively `__builtin_add_overflow(a, b, &sum)`.

### 3. `display_name` — dangling `std::string_view`
**Location:** `return std::string(it.prefix) + it.suffix;`

**Reason / consequence:** the temporary `std::string` (prefix + suffix concatenated) is destroyed at the end of the return statement, leaving the returned `std::string_view` pointing at dead storage — **undefined behaviour** on every use. Even if it looks like a "view of a string" the view cannot outlive the temporary.

**Fix:** return by value, e.g. change the signature to `std::string display_name(const Item& it)` (let NRVO avoid copies), or return a `std::string` that's genuinely viewable. There is no contiguous storage to view.

### 4. `remove_negatives` — invalid iterator after erase
**Location:** `for (...; ++it) if (*it < 0) v.erase(it);`

**Reason / consequence:** after `v.erase(it)`, `it` is invalidated (and everything after it is invalidated). The loop then does `++it` on a stale iterator — **undefined behaviour**, skipped/re-processed elements, wrong `v`, or a crash. Erase must not happen while iterating a vector by dereferencing the iterator afterward.

**Fix (either):**
```cpp
auto it = v.begin();
while (it != v.end())
    if (*it < 0) it = v.erase(it);   // erase returns the next valid iterator
    else         ++it;
```
or the erase–remove idiom:
```cpp
v.erase(std::remove_if(v.begin(), v.end(), [](int x) { return x < 0; }), v.end());
```

### 5. `at_or_default` — **correct**
**Location:** the whole body.

**Analysis:** the short-circuit order is right: `i >= 0` guards the `static_cast<size_t>(i)` (a negative cast would wrap to a huge `size_t` and the `< v.size()` check would then be meaningless — but it never executes). Once `i >= 0`, the cast is harmless and `v[i]`'s implicit conversion to `size_t` is safe. Bounds are checked and `-1` is returned otherwise. No defect. (Note the ordering matters — flipping the conditions or hoisting the cast would make this buggy.)

### 6. `rotl` — shift by 32 when `r == 0`
**Location:** `return (x << r) | (x >> (32 - r));`

**Reason / consequence:** the contract says `r ∈ [0, 31]`, so `r == 0` is legal, and then `32 - r == 32` — a 32-bit shift by 32 on a `uint32_t` is **undefined behaviour**. (Any `r ≥ 32` or `r < 0` would also be UB, though outside the contract.)

**Fix:**
```cpp
uint32_t rotl(uint32_t x, unsigned r) {   // r in [0, 31]
    if (r == 0) return x;
    return (x << r) | (x >> (32 - r));
}
```
(or normalise: `r &= 31; return (x << r) | (x >> ((32 - r) & 31));` — though that still needs the r==0 case handled explicitly for clarity.)

## Summary table

| Function | Defect | Class |
|---|---|---|
| `parse_len` | Misaligned/aliasing dereference; wrong endianness; potential OOB | UB + logic |
| `add_overflows` | Signed overflow UB; wrong predicate | UB + logic |
| `display_name` | `string_view` to destroyed temporary | UB |
| `remove_negatives` | Erase then `++it` on stale iterator | UB + logic |
| `at_or_default` | — | OK |
| `rotl` | `x >> 32` when `r == 0` | UB |

### Answer B

**C++17 – UB / logic defects**

### 1. `parse_len(const uint8_t* p)`

```cpp
return *reinterpret_cast<const int32_t*>(p);
```

* **Reason** – Dereferencing a `int32_t*` built from a `uint8_t*` requires the address to be suitably aligned for `int32_t`. On most targets an unaligned access is UB / SIGBUS. The reinterpret-cast also breaks the effective-type / strict-aliasing rules for a buffer that is really a sequence of `uint8_t` objects. Endianness is assumed host order.
* **Consequence** – Crash / wrong value on unaligned access, undefined behaviour, non-portable network parsing.
* **Fix** – Copy out of the buffer, never dereference misaligned pointer.

```cpp
int32_t parse_len(const uint8_t* p) {
    int32_t v;
    std::memcpy(&v, p, sizeof v);          // defined, no alignment requirement
    // optionally byteswap for network order
    return v;
}
```

### 2. `add_overflows(int a, int b)`

```cpp
return a + b < a;
```

* **Reason** – Signed overflow is UB in C++. `a + b` may overflow before the comparison. Even if overflow were defined, `a + b < a` is not a correct overflow test: for `b < 0` the expression is true with no overflow, e.g. `5 + (-3) < 5`.
* **Consequence** – UB, false positives/negatives for overflow detection.
* **Fix** – Check signs before the addition or use a builtin.

```cpp
bool add_overflows(int a, int b) {
    int sum;
    return __builtin_add_overflow(a, b, &sum);
    // or manual:  if b>0 return a>INT_MAX-b; if b<0 return a<INT_MIN-b;
}
```

### 3. `display_name`

```cpp
return std::string(it.prefix) + it.suffix;
```

* **Reason** – `std::string(it.prefix) + it.suffix` creates a temporary `std::string`. Returning a `std::string_view` that refers to that temporary makes the view dangle as soon as the temporary is destroyed.
* **Consequence** – Use-after-free / dangling reference, UB on any use of the view.
* **Fix** – Return a `std::string` or build the view from storage that outlives the call.

```cpp
std::string display_name(const Item& it) {
    return std::string(it.prefix) + it.suffix;
}
// or if Item members are persistent: return std::string_view of them
```

### 4. `remove_negatives`

```cpp
for (auto it = v.begin(); it != v.end(); ++it)
    if (*it < 0) v.erase(it);
```

* **Reason** – `vector::erase` invalidates the iterator `it` and all iterators after it. `++it` is then performed on an invalid iterator. `erase` also returns the iterator to the element that follows the erased one, which is ignored.
* **Consequence** – Undefined behaviour, skipped elements, possible crash.
* **Fix** – Erase-remove idiom or use the iterator returned by `erase`.

```cpp
void remove_negatives(std::vector<int>& v) {
    for (auto it = v.begin(); it != v.end(); ) {
        if (*it < 0) it = v.erase(it);
        else ++it;
    }
}
// preferred:
v.erase(std::remove_if(v.begin(), v.end(), [](int x){return x<0;}), v.end());
```

### 5. `at_or_default`

```cpp
return (i >= 0 && static_cast<size_t>(i) < v.size()) ? v[i] : -1;
```

No UB in C++17. The short-circuit prevents the `static_cast<size_t>` from being evaluated for negative `i`. The only design issue is that `-1` is a legitimate value that could be confused with “not found”. That is a logic choice, not UB.

### 6. `rotl`

```cpp
return (x << r) | (x >> (32 - r));
```

* **Reason** – For `r == 0` the right shift is `x >> 32`. Shifting an unsigned 32-bit value by ≥ width is UB. The specification says `r in [0,31]` so `r = 0` is allowed.
* **Consequence** – Undefined behaviour for `r == 0`, and also for any `r` outside 1..31.
* **Fix** – Guard / mask the rotation amount.

```cpp
uint32_t rotl(uint32_t x, unsigned r) {
    r &= 31;
    if (r == 0) return x;
    return (x << r) | (x >> (32 - r));
}
```

These changes remove the undefined behaviour and the logic errors while keeping the intended semantics.

### Answer C

**Defect Summary**

| Location | Defect | Reason (UB / logic) | Consequence | Suggested Fix |
|----------|--------|---------------------|-------------|---------------|
| `parse_len` – line 1 | **Dereferencing an un‑aligned or improperly‑typed pointer** | `p` may not be aligned to `int32_t`, and `int32_t` is not the declared type of the data in a raw network buffer → violates strict‑aliasing and alignment rules. | Undefined behavior; may crash, read garbage, or trigger a SIGBUS. | Read the bytes with `std::memcpy` (or `std::bit_cast` in C++20) and convert endianness if needed. <br>```cpp<br>int32_t parse_len(const uint8_t* p){<br>    int32_t val; std::memcpy(&val,p,sizeof(val));<br>    return ntohl(val);<br>}<br>``` |
| `add_overflows` – line 4 | **Signed integer overflow in the expression `a+b`** | Signed overflow is UB in C++17. | Undefined behavior – the comparison may produce any result, potentially masking real overflows or crashing. | Detect overflow without performing the addition. For example: <br>```cpp<br>bool add_overflows(int a, int b){<br>    if (b > 0 && a > INT_MAX - b) return true;  // positive overflow<br>    if (b < 0 && a < INT_MIN - b) return true;  // negative overflow<br>    return false;<br>}<br>``` |
| `display_name` – line 9 | **Returning a `std::string_view` that refers to a temporary** | The expression `std::string(it.prefix) + it.suffix` creates a temporary `std::string`. The `string_view` returned points into that temporary, which is destroyed when the function returns. | Dangling reference → undefined behavior; reading it yields garbage or crashes. | Return `std::string` instead, or build the string in a stable buffer. <br>```cpp<br>std::string display_name(const Item& it){<br>    return std::string(it.prefix) + it.suffix;<br>}<br>``` |
| `remove_negatives` – line 13 | **Iterator invalidation after `erase`** | `erase(it)` invalidates `it`. The loop’s `++it` then operates on an invalid iterator, causing skips or UB. | Elements after the erased one may be skipped or the loop may dereference an invalid iterator, leading to crashes or corrupted data. | Use the iterator returned by `erase`: <br>```cpp<br>void remove_negatives(std::vector<int>& v){<br>    for(auto it=v.begin(); it!=v.end();){<br>        if(*it<0) it = v.erase(it);<br>        else ++it;<br>    }<br>}<br>``` |
| `rotl` – line 23 | **Undefined shift when `r == 0`** | Shifting right by 32 (`x >> (32 - r)`) when `r==0` is UB (shift count equal to the width of the type). | Undefined behavior – could read garbage or crash. | Guard against `r==0`: <br>```cpp<br>uint32_t rotl(uint32_t x, unsigned r){<br>    if(r==0) return x;<br>    return (x<<r)|(x>>(32-r));<br>}<br>``` |
| `at_or_default` – line 18 | – | No UB; the signed‑to‑unsigned conversion is guarded by `i>=0`. | – | – |

**Notes**

* The other functions are logically correct under their preconditions.  
* In production code, consider adding static assertions or `assert` statements to enforce preconditions (e.g., alignment for `parse_len`, valid rotation range for `rotl`).

### Answer D

Here is the review of the provided C++17 functions.

### 1. `parse_len`
* **Location:** `int32_t parse_len(const uint8_t* p)`
* **Reason:** 
    1. **Strict Aliasing Violation:** Casting `uint8_t*` to `int32_t*` and dereferencing it violates the C++ strict aliasing rules.
    2. **Alignment Issue:** `p` might not be aligned to a 4-byte boundary, which is required for `int32_t` on many architectures.
    3. **Endianness:** It assumes the host endianness matches the network buffer (which is typically Big-Endian).
* **Consequence:** Undefined Behavior (UB), potential crashes on strict-alignment architectures (like some ARM), or incorrect values due to endianness mismatch.
* **Fix:** Use `std::memcpy` to safely extract the bytes and `ntohl` (from `<arpa/inet.h>` or similar) to handle endianness.
  ```cpp
  int32_t parse_len(const uint8_t* p) {
      int32_t val;
      std::memcpy(&val, p, sizeof(val));
      return ntohl(val);
  }
  ```

### 2. `add_overflows`
* **Location:** `bool add_overflows(int a, int b)`
* **Reason:** Signed integer overflow is Undefined Behavior in C++. 
* **Consequence:** Because overflow is UB, the compiler is allowed to assume that `a + b` will never overflow. Consequently, it may optimize the entire expression `a + b < a` to `false`, making the function useless for detecting overflow.
* **Fix:** Check for overflow before performing the addition.
  ```cpp
  bool add_overflows(int a, int b) {
      if (b > 0 && a > std::numeric_limits<int>::max() - b) return true;
      if (b < 0 && a < std::numeric_limits<int>::min() - b) return true;
      return false;
  }
  ```

### 3. `display_name`
* **Location:** `std::string_view display_name(const Item& it)`
* **Reason:** Returning a `std::string_view` that points to a temporary `std::string`. The expression `std::string(it.prefix) + it.suffix` creates a temporary `std::string` object that is destroyed at the end of the return statement.
* **Consequence:** Use-after-free / Dangling pointer. The returned `string_view` points to memory that has already been deallocated.
* **Fix:** Return a `std::string` instead of a `std::string_view`.
  ```cpp
  std::string display_name(const Item& it) {
      return std::string(it.prefix) + it.suffix;
  }
  ```

### 4. `remove_negatives`
* **Location:** `void remove_negatives(std::vector<int>& v)`
* **Reason:** Iterator invalidation. Calling `v.erase(it)` invalidates the iterator `it`. The loop then attempts to increment the invalidated iterator (`++it`).
* **Consequence:** Undefined Behavior, typically resulting in a crash or skipping elements.
* **Fix:** Use the "Erase-Remove" idiom.
  ```cpp
  void remove_negatives(std::vector<int>& v) {
      v.erase(std::remove_if(v.begin(), v.end(), [](int i) { return i < 0; }), v.end());
  }
  ```

### 5. `at_or_default`
* **Location:** `int at_or_default(const std::vector<int>& v, int i)`
* **Reason:** Logic bug (Ambiguity). The function uses `-1` as a sentinel for "out of bounds," but `-1` could also be a valid value stored within the vector.
* **Consequence:** The caller cannot distinguish between an index error and a valid `-1` value.
* **Fix:** Use `std::optional<int>` to represent the possibility of no value.
  ```cpp
  std::optional<int> at_or_default(const std::vector<int>& v, int i) {
      return (i >= 0 && static_cast<size_t>(i) < v.size()) ? std::make_optional(v[i]) : std::nullopt;
  }
  ```

### 6. `rotl`
* **Location:** `uint32_t rotl(uint32_t x, unsigned r)`
* **Reason:** Shift amount out of range. If `r` is `0`, the expression `x >> (32 - r)` becomes `x >> 32`. In C++, shifting a value by a number of bits equal to or greater than the width of the type is Undefined Behavior.
* **Consequence:** Undefined Behavior; the result may be unpredictable or different on different CPUs.
* **Fix:** Use a mask to ensure the shift amount is within `[0, 31]`.
  ```cpp
  uint32_t rotl(uint32_t x, unsigned r) {
      return (x << (r & 31)) | (x >> ((-r) & 31));
  }
  ```

### Answer E

### Code Review Report

#### 1. `parse_len`
*   **Location:** `int32_t parse_len(const uint8_t* p)`
*   **Reason:** 
    *   **Alignment Violation:** Casting a `uint8_t*` to an `int32_t*` and dereferencing it is undefined behavior if `p` is not aligned to a 4-byte boundary.
    *   **Strict Aliasing Violation:** Accessing an object of one type (`uint8_t`) through a pointer of an incompatible type (`int32_t`) violates strict aliasing rules.
    *   **Endianness (Logic):** The function assumes host endianness, which may not match the network buffer's endianness (usually big-endian).
*   **Consequence:** Undefined behavior, which may result in crashes (on architectures requiring strict alignment) or incorrect data due to endianness mismatch.
*   **Fix:** Use `std::memcpy` to safely copy bytes, and use `ntohl` (or a similar endianness conversion) to ensure correct interpretation.
    ```cpp
    int32_t parse_len(const uint8_t* p) {
        int32_t val;
        std::memcpy(&val, p, sizeof(val));
        return ntohl(val); // Assuming network order is big-endian
    }
    ```

#### 2. `add_overflows`
*   **Location:** `bool add_overflows(int a, int b)`
*   **Reason:** Signed integer overflow is Undefined Behavior in C++. The expression `a + b` is evaluated before the comparison.
*   **Consequence:** The compiler may optimize away the check entirely, assuming that signed overflow cannot occur, leading to incorrect logic.
*   **Fix:** Check for potential overflow before performing the addition using compiler intrinsics or manual bounds checking.
    ```cpp
    bool add_overflows(int a, int b) {
        int res;
        return __builtin_add_overflow(a, b, &res);
    }
    ```

#### 3. `display_name`
*   **Location:** `std::string_view display_name(const Item& it)`
*   **Reason:** Returning a `std::string_view` that points to a temporary `std::string` created by the expression `std::string(it.prefix) + it.suffix`.
*   **Consequence:** The temporary `std::string` is destroyed at the end of the expression, leaving the returned `std::string_view` as a dangling pointer. Using it results in Use-After-Free (UB).
*   **Fix:** Return a `std::string` to ensure the caller owns the lifetime of the data.
    ```cpp
    std::string display_name(const Item& it) {
        return std::string(it.prefix) + it.suffix;
    }
    ```

#### 4. `remove_negatives`
*   **Location:** `void remove_negatives(std::vector<int>& v)`
*   **Reason:** Iterator invalidation. Calling `v.erase(it)` invalidates the iterator `it`. Incrementing the invalidated iterator (`++it`) in the loop header is undefined behavior.
*   **Consequence:** Undefined behavior, likely leading to crashes or skipping elements.
*   **Fix:** Use the erase-remove idiom or `std::erase_if` (C++20).
    ```cpp
    void remove_negatives(std::vector<int>& v) {
        v.erase(std::remove_if(v.begin(), v.end(), [](int n) { return n < 0; }), v.end());
    }
    ```

#### 5. `rotl`
*   **Location:** `uint32_t rotl(uint32_t x, unsigned r)`
*   **Reason:** If `r` is `0`, the expression `x >> (32 - r)` becomes `x >> 32`. Shifting a 32-bit integer by its bit-width (or more) is undefined behavior.
*   **Consequence:** Undefined behavior, which can result in unexpected values or processor-specific behavior.
*   **Fix:** Handle the zero case or use a mask to ensure the shift amount is within `[0, 31]`.
    ```cpp
    uint32_t rotl(uint32_t x, unsigned r) {
        if (r == 0) return x;
        return (x << r) | (x >> (32 - r));
    }
    ```

### Answer F

The workspace is empty; the code is provided inline, so the review is based on that. Here it is:

## 1. `parse_len(const uint8_t* p)` — UB: misalignment + strict aliasing, plus endianness/bounds issues

- **Location:** `return *reinterpret_cast<const int32_t*>(p);`
- **Reason:**
  - `p` points into a network buffer at *any offset*, so it is not guaranteed to be 4-byte aligned. Forming an `int32_t*` and dereferencing it is undefined behavior (misaligned access) regardless of whether the host happens to tolerate it.
  - Reads a `uint8_t`-typed buffer through an `int32_t` glvalue. Per the aliasing rules, an object may only be accessed through a glvalue of its own dynamic type (or an allowed alias); `int32_t` is not one of those for a `uint8_t[]`/`std::byte` buffer. Type-punning via `reinterpret_cast` is UB here.
- **Consequence:** Garbled or misread length on real hardware, potential crash, and it is precisely the kind of access the optimizer is free to "simplify" into wrong code.
- **Endianness:** network byte order is big-endian; a reinterpret-cast simply re-parses the bytes as host-endian. On little-endian hosts the returned value is byte-swapped.
- **Bounds:** no check that at least 4 bytes remain from `p` — reading past the end is UB.
- **Fix:** assemble the value from the bytes explicitly (and validate the remaining length first):
  ```cpp
  int32_t parse_len(const uint8_t* p, size_t remaining) {
      if (remaining < 4) return -1;             // or throw / assert
      uint32_t v = (uint32_t(p[0]) << 24) | (uint32_t(p[1]) << 16) |
                   (uint32_t(p[2]) << 8)  |  uint32_t(p[3]);
      return static_cast<int32_t>(v);
  }
  ```
  (Portable C++17; on a byte-order-aware host `std::ntohl` after a `std::memcpy` also works. Note `static_cast<int32_t>` of a value above `INT_MAX` is implementation-defined pre-C++20 — fine for lengths < 2^31.)

## 2. `add_overflows(int a, int b)` — UB + logic errors

- **Location:** `return a + b < a;`
- **Reason 1 — UB:** signed integer overflow is undefined behavior, full stop. The function is not "a UB-free way" of detecting overflow; the `a + b` computation itself is the problem, whether it happens to wrap correctly in practice or not.
- **Reason 2 — logic bugs (it detects a strict subset, with false positives and false negatives):**
  - `a = 5, b = -3` → sum `2 < a` → reports "overflow" though none occurred (mixed signs).
  - `a = -2^30, b = -2^30` → sum `INT_MIN` is exactly representable → `INT_MIN < a` → reports overflow though there is none.
  - `a = -2^30, b = -2^31` → sum wraps to `2^30`, `2^30 < -2^30` is false → reports no overflow though it did.
- **Consequence:** Silently wrong overflow verdicts, plus UB that can be exploited by the optimizer.
- **Fix:** check bounds without forming the sum:
  ```cpp
  bool add_overflows(int a, int b) {
      if (b > 0 && a > std::numeric_limits<int>::max() - b) return true;
      if (b < 0 && a < std::numeric_limits<int>::min() - b) return true;
      return false;
  }
  ```
  (Alternatively use a compiler builtin such as `__builtin_add_overflow(a, b, &sum)` where available.)

## 3. `display_name(const Item& it)` — dangling `std::string_view` returned from a temporary

- **Location:** `return std::string(it.prefix) + it.suffix;`
- **Reason:** the return type is `std::string_view`, but the returned object is a temporary `std::string` (and its internal buffer). `std::string_view` does not own — it references the temporary's buffer. The temporary is destroyed at the end of the return statement, so the view dangles immediately.
- **Consequence:** every caller reads a dangling string → use-after-free, garbage output / crash.
- **Fix:** change the return type to `std::string` (by value) so the caller owns the concatenated name:
  ```cpp
  std::string display_name(const Item& it) { return it.prefix + it.suffix; }
  ```
  If a view is genuinely required (no copy), the combined string must be stored in caller-owned/longer-lived storage and the view built from that.

## 4. `remove_negatives(std::vector<int>& v)` — erase under iteration

- **Location:** `v.erase(it)` inside `for (auto it = v.begin(); ...)` over the same range.
- **Reason:** erasing the element at `it` invalidates `it` (and any following iterators). The loop body then dereferences/advances `it` — undefined behavior. (Even ignoring the invalidation, the walk would skip a neighbor.)
- **Consequence:** UB — the loop may skip elements, crash, or produce arbitrary results; not deterministic.
- **Fix:** use the remove-erase idiom:
  ```cpp
  v.erase(std::remove_if(v.begin(), v.end(), [](int x){ return x < 0; }), v.end());
  ```

## 5. `at_or_default(const std::vector<int>& v, int i)` — no UB; sentinel ambiguity only

- **Reason:** the bounds check `i >= 0 && static_cast<size_t>(i) < v.size()` is correct (short-circuit makes the cast safe), so `v[i]` is only accessed in-bounds. **No undefined behavior.**
- **Logic/design weakness:** the sentinel `-1` conflates "out of range" with a legitimate stored `int` value `-1` — a caller cannot distinguish the two.
- **Fix:** return `std::optional<int>`:
  ```cpp
  std::optional<int> at_or_default(const std::vector<int>& v, int i) {
      if (i < 0 || static_cast<size_t>(i) >= v.size()) return std::nullopt;
      return v[i];
  }
  ```
  (Or keep the sentinel but document the ambiguity.)

## 6. `rotl(uint32_t x, unsigned r)` — shift by 32 at `r == 0`

- **Location:** `(x << r) | (x >> (32 - r))`
- **Reason:** the contract allows `r == 0`, but then `32 - r == 32`, and shifting a 32-bit value by ≥ 32 is undefined behavior. The left shift is fine, so `r == 0` is the one broken case. Also `r ≥ 32` (violating the precondition) would be UB again.
- **Consequence:** UB at `r == 0` (the most common case for a rotation helper), plus the possibility that the compiler assumes `r` is non-zero and optimizes the wrong branch.
- **Fix:**
  ```cpp
  uint32_t rotl(uint32_t x, unsigned r) {
      assert(r < 32);
      if (r == 0) return x;
      return (x << r) | (x >> (32 - r));
  }
  ```
  (Bit-twiddle-free alternative: `__builtin_rotl` / `std::rotl` equivalent if the compiler provides one.)

---

### Summary

| Function | UB? | Logic bug? | Severity |
|---|---|---|---|
| `parse_len` | ✅ misalign + aliasing (+ OOB if short) | ✅ endianness | High |
| `add_overflows` | ✅ signed overflow | ✅ false pos/neg | High |
| `display_name` | ✅ dangling view | — | High |
| `remove_negatives` | ✅ erase during iteration | ✅ skipped elements | High |
| `at_or_default` | — | sentinel ambiguity (design) | Low |
| `rotl` | ✅ `r == 0` | precondition not enforced | Medium |

`at_or_default` is the only one with no UB, and even it deserves the `std::optional` treatment.

### Answer G

No source files in the working directory, so I'm reviewing the code as given. Six functions, five with defects:

---

## 1. `parse_len` — aliasing, alignment, endianness, bounds

**Location:** line 3, `*reinterpret_cast<const int32_t*>(p)`

**Reasons:**
- **Strict-aliasing violation (UB):** reading an `int32_t` through an `int32_t*` when the object is only `uint8_t` (the standard exception only covers `char`/`unsigned char`/`std::byte` pointers).
- **Unaligned access (UB):** `p` may point to *any* offset in the buffer; `int32_t*` typically requires 4-byte alignment.
- **Byte order:** network buffers are big-endian; a host read silently produces wrong values on little-endian machines.
- **No bounds check:** `p` is only guaranteed to point into the buffer, not to 4 bytes of it.

**Consequence:** undefined behavior (the compiler may optimize the read away or assume it never overlaps the `uint8_t` region), plus wrong lengths from endianness, plus crashes on misaligned reads.

**Fix:**
```cpp
#include <cstdint>
#include <cstring>

int32_t parse_len(const uint8_t* p) {
    // p must point to at least 4 bytes
    int32_t v;
    std::memcpy(&v, p, sizeof v);   // well-defined for any alignment/aliasing
    return v;                       // convert endianness if the buffer is network order
}
```
If the buffer is network order, convert explicitly:
```cpp
return static_cast<int32_t>(
    (p[0] << 24) | (p[1] << 16) | (p[2] << 8) | p[3]);
```

---

## 2. `add_overflows` — signed overflow UB, one-directional detection

**Location:** line 6, `a + b < a`

**Reasons:**
- **Signed overflow is UB (already at the point of the `+`):** the comparison never gets a meaningful result when overflow happens — the UB happens before the check.
- **Logic bug:** `a + b < a` only catches positive overflow (wrap into negative). It misses negative overflow (e.g., `INT_MIN + -1` wraps to positive, `a + b > a`).

**Consequence:** undefined behavior on the exact inputs you're trying to detect; silent wrong answers for underflow.

**Fix:**
```cpp
#include <climits>

bool add_overflows(int a, int b) {
    if (b > 0) return a > INT_MAX - b;   // no overflow in this subtraction
    if (b < 0) return a < INT_MIN - b;
    return false;
}
```
(On GCC/Clang, `__builtin_add_overflow(a, b, c)` is the simpler route.)

---

## 3. `display_name` — dangling `string_view` (use-after-free)

**Location:** line 9, `return std::string(it.prefix) + it.suffix;`

**Reason:** The `+` produces a **temporary `std::string`**, which is converted to `std::string_view` and returned. The temporary is destroyed at the end of the return statement (full-expression), so the returned view points to freed memory.

**Consequence:** any use of the returned view (print, compare, copy) is use-after-free — heap corruption, crashes, or silent garbage. This is arguably the most dangerous bug in the set.

**Fix:** pick one of:
- Return owned data:
  ```cpp
  std::string display_name(const Item& it) {
      return std::string(it.prefix) + it.suffix;
  }
  ```
- Or keep the `string_view` API but source the view from stable storage that outlives the call (e.g., a `std::string` member of `Item` holding the combined name):
  ```cpp
  std::string_view display_name(const Item& it) { return it.name; }
  ```
  You cannot return a `string_view` over freshly constructed data with a `const Item&` — the view has no owner to live.

---

## 4. `remove_negatives` — iterator invalidation + skipped elements

**Location:** lines 13–14, `v.erase(it)` then `++it`

**Reasons:**
- **UB:** `vector::erase` invalidates the erased iterator (and all iterators/pointers from it on). `++it` on the invalid iterator is undefined behavior.
- **Logic bug:** even if the increment "worked", the element shifted into the erased slot is never examined, so negatives are skipped. Example `[1, -1, -2, 3]` → after erasing `-1`, the loop moves past `-2` and it remains in the vector.

**Consequence:** UB on any input containing a negative, plus silently retained negatives even on "lucky" platforms.

**Fix (erase–remove idiom):**
```cpp
#include <algorithm>

void remove_negatives(std::vector<int>& v) {
    v.erase(std::remove_if(v.begin(), v.end(),
                           [](int x) { return x < 0; }), v.end());
}
```
Or if you want to keep the manual loop:
```cpp
for (auto it = v.begin(); it != v.end(); )
    if (*it < 0) it = v.erase(it);   // erase returns the next iterator
    else ++it;
```

---

## 5. `at_or_default` — clean

**Location:** lines 17–18. **No defect.** The `i >= 0 &&` short-circuit guarantees the `static_cast<size_t>(i)` is only performed for non-negative `i`, so no negative wraps into a huge `size_t`, and `v[i]` is only evaluated in range. (It *would* be a bug with the operand order swapped — worth a code comment so someone doesn't "fix" it that way.)

---

## 6. `rotl` — shift by 32 when `r == 0`

**Location:** line 21, `x >> (32 - r)`

**Reason:** The documented domain is `r ∈ [0, 31]`. For `r == 0`, the shift count is `32`, which equals the width of `uint32_t`. A shift count ≥ the object width is undefined behavior (the result of `x >> 32` is not just "0" — it's UB, and the compiler may assume it's never zero and delete code).

**Consequence:** `rotl(x, 0)` — a perfectly valid input per the comment — is undefined behavior.

**Fix:**
```cpp
uint32_t rotl(uint32_t x, unsigned r) {
    r %= 32;
    return r == 0 ? x : (x << r) | (x >> (32 - r));
}
```

---

### Summary

| Function | Defect | Severity |
|---|---|---|
| `parse_len` | aliasing + unaligned read + endianness + no bounds check | UB + wrong data |
| `add_overflows` | UB from `a + b` before detection; misses underflow | UB + logic |
| `display_name` | view over destroyed temporary | use-after-free |
| `remove_negatives` | erased-iterator increment; skipped elements | UB + logic |
| `at_or_default` | — | clean |
| `rotl` | shift by 32 for `r == 0` | UB |

### Answer H

Defects found:

1. `parse_len(p)` — misaligned direct cast.  
   Location: `*reinterpret_cast<const int32_t*>(p)`.  
   Reason: `p` can point at any buffer offset, so it may not be aligned for `int32_t`; dereferencing an unaligned `int32_t*` is undefined behavior.  
   Consequence: crash or garbage value/UB.  
   Fix: do not dereference the cast pointer; use `memcpy`/explicit byte assembly after a bounds check.

2. `parse_len(p)` — out-of-bounds read.  
   Location: same function; signature has no length.  
   Reason: if only fewer than `sizeof(int32_t)` bytes remain, `p[0..3]`/the cast read goes past the buffer.  
   Consequence: undefined read/crash/leak.  
   Fix: take a buffer length (or `std::span`/`std::string_view`) and check `n >= sizeof(int32_t)` before reading.

3. `parse_len(p)` — strict-aliasing/type-punning plus network endianness.  
   Location: same function.  
   Reason: accessing bytes through `int32_t` lvalue is type-punning (`uint8_t` is not validly accessed as `int32_t`; `memcpy`/explicit byte math is required), and network data is normally big-endian while the cast uses host order.  
   Consequence: wrong value or UB.  
   Fix: after bounds checking, assemble the value explicitly, e.g. network order:
   ```cpp
   uint32_t v = uint32_t(p[0]) << 24 | uint32_t(p[1]) << 16
              | uint32_t(p[2]) << 8  | uint32_t(p[3]);
   ```
   or use `std::memcpy` only if the field is host-endian.

4. `add_overflows(a, b)` — signed overflow UB and incomplete logic.  
   Location: `return a + b < a;`.  
   Reason: `a + b` may overflow `int`; in C++17 signed overflow is UB, even though the function is meant to detect it. Even with wraparound, the condition does not reliably detect negative-overflow (`a=INT_MIN, b=-1` wraps to a large positive value, so `a+b < a` is false).  
   Consequence: false negatives, or UB.  
   Fix:
   ```cpp
   if (b > 0 && a > INT_MAX - b) return true;
   if (b < 0 && a < INT_MIN - b) return true;
   return false;
   ```
   or use `long long` / `std::numeric_limits<int>`.

5. `display_name(it)` — returned `std::string_view` dangles.  
   Location: `return std::string(it.prefix) + it.suffix;`.  
   Reason: the concatenation produces a temporary `std::string` that is destroyed at the return; the returned view references it.  
   Consequence: dangling view; later use is UB/garbage.  
   Fix: return `std::string` (change the return type), or write into a caller-provided string/view; do not return a view of a temporary.

6. `remove_negatives(v)` — iterator invalidation while erasing.  
   Location: `if (*it < 0) v.erase(it);` followed by `++it`.  
   Reason: `v.erase(it)` invalidates `it`; incrementing it is UB. Even with the return value, `++it` would skip the element following the erased one.  
   Consequence: undefined behavior and/or missed elements.  
   Fix: use erase-remove, or update the iterator to the erase return:
   ```cpp
   auto it = v.begin();
   while (it != v.end()) {
       if (*it < 0) it = v.erase(it);
       else ++it;
   }
   // or: v.erase(std::remove_if(v.begin(), v.end(), [](int x){ return x < 0; }), v.end());
   ```

7. `rotl(x, r)` — shift by 32 when `r == 0`.  
   Location: `x >> (32 - r)`.  
   Reason: for `r == 0`, `32 - r == 32`; shifting a `uint32_t` by 32 is UB.  
   Consequence: UB for the otherwise normal “no-op” case.  
   Fix:
   ```cpp
   r %= 32;
   if (r == 0) return x;
   return (x << r) | (x >> (32 - r));
   ```

Notes:
- `at_or_default(v, i)` has no UB: the negative check short-circuits the cast, and the non-negative index is bounds-checked. However, using `-1` as the default is ambiguous with a legitimately stored `-1`; consider `std::optional<int>`, or `size_t` index / a bool “found” output.

Also avoid depending on `int`/`int32_t` overload details: for `parse_len`, use an explicit network-byte-order interpretation and bounds/length argument; if the field is signed, parse/cast deliberately rather than relying on host-endian object representation.

### Answer I

**1. `parse_len`**

```cpp
int32_t parse_len(const uint8_t* p) {
    return *reinterpret_cast<const int32_t*>(p);
}
```
* Location: dereference of `reinterpret_cast<const int32_t*>(p)`
* Reason: 
  * Alignment – `p` can point to any offset in a network buffer. An `int32_t` requires `alignof(int32_t)` alignment. Dereferencing a mis-aligned pointer is UB on most ABIs.
  * Strict aliasing / object lifetime – the memory holds `uint8_t` bytes, not an `int32_t` object. Reading it as `int32_t` is an aliasing violation and the object is not alive.
  * Endianness – network order vs host order is ignored.
* Consequence: crash / SIGBUS on mis-aligned access, undefined value, non-portable.
* Fix: copy bytes with `memcpy` and convert endian:
```cpp
int32_t parse_len(const uint8_t* p) {
    int32_t v;
    std::memcpy(&v, p, sizeof(v));
    v = ntohl(v);          // or manual byte swap
    return v;
}
```
`uint8_t`/`unsigned char` may alias anything, so reading via `char` is safe; never cast the pointer.

**2. `add_overflows`**

```cpp
bool add_overflows(int a, int b) { return a + b < a; }
```
* Reason: Signed integer overflow is UB in C++17. `a + b` may overflow and the comparison is then undefined. The test `a + b < a` is only correct for unsigned wrap-around. For signed values it is wrong e.g. `a = -5, b = -10` gives `-15 < -5` true with no overflow.
* Consequence: UB on overflow, false positives for negative addition.
* Fix: use defined overflow detection:
```cpp
bool add_overflows(int a, int b) {
    int r;
    return __builtin_add_overflow(a, b, &r); // or manual check
}
```
For signed: check signs and avoid overflow before adding, or cast to unsigned for detection.

**3. `display_name`**

```cpp
std::string_view display_name(const Item& it) {
    return std::string(it.prefix) + it.suffix;
}
```
* Reason: `std::string(it.prefix) + it.suffix` creates two temporaries. `std::string_view` is constructed from the temporary `std::string` which is destroyed at the end of the return statement. The view dangles.
* Consequence: use-after-free / dangling reference, UB when the view is used.
* Fix: return a `std::string` or build a persistent buffer:
```cpp
std::string display_name(const Item& it) {
    return std::string(it.prefix) + it.suffix;
}
```
If a view is required, return a `std::string` and let the caller keep it, or build into a static/thread_local buffer.

**4. `remove_negatives`**

```cpp
void remove_negatives(std::vector<int>& v) {
    for (auto it = v.begin(); it != v.end(); ++it)
        if (*it < 0) v.erase(it);
}
```
* Reason: `v.erase(it)` invalidates `it` and all iterators at/after it. The `for` loop then does `++it` on an invalidated iterator. `erase` also invalidates the increment, causing skipped elements.
* Consequence: UB, skipped elements, possible crash.
* Fix: use the iterator returned by `erase`, or erase-remove idiom:
```cpp
for (auto it = v.begin(); it != v.end(); ) {
    if (*it < 0) it = v.erase(it);
    else ++it;
}
```
Preferred: `v.erase(std::remove_if(v.begin(), v.end(), [](int x){return x<0;}), v.end());`

**5. `at_or_default`**

```cpp
int at_or_default(const std::vector<int>& v, int i) {
    return (i >= 0 && static_cast<size_t>(i) < v.size()) ? v[i] : -1;
}
```
No strict UB, but a logic defect: returning `-1` as sentinel collides with a legitimate element value `-1`. The signed/unsigned cast is safe because `&&` short-circuits when `i < 0`. If a sentinel is required, return `std::optional<int>` or a separate bool.
Fix:
```cpp
std::optional<int> at_or_default(const std::vector<int>& v, int i) {
    if (i >= 0 && static_cast<size_t>(i) < v.size()) return v[i];
    return std::nullopt;
}
```

**6. `rotl`**

```cpp
uint32_t rotl(uint32_t x, unsigned r) {
    return (x << r) | (x >> (32 - r));
}
```
* Reason: When `r == 0`, the right shift is `x >> 32`. Shifting by an amount ≥ width of the type is UB. The comment says `r in [0,31]`, so `r==0` is allowed and triggers UB. Also `x << r` is defined for unsigned but shift ≥32 is UB.
* Consequence: undefined behaviour for `r==0`, implementation-dependent result.
* Fix: guard zero / normalise:
```cpp
uint32_t rotl(uint32_t x, unsigned r) {
    r %= 32;
    if (r == 0) return x;
    return (x << r) | (x >> (32 - r));
}
```
or use `std::rotl` in C++20.

### Answer J

I reviewed the six functions against C++17 semantics. Five have defects; `at_or_default` is clean (the redundant cast/check are redundant, not buggy). Details:

## 1. `parse_len` — `reinterpret_cast` + dereference (aliasing / alignment / bounds)

- **Location:** `return *reinterpret_cast<const int32_t*>(p);`
- **Reason:** The buffer is `uint8_t` storage, read through an `int32_t` lvalue. That violates strict aliasing (reading an object through an incompatible type) and — since `p` may sit at any offset — the pointer is not guaranteed 4-byte aligned, which makes the dereference UB outside alignment-tolerant environments. There is also no check that 4 bytes remain.
- **Consequence:** Undefined behavior — on strict-aliasing-optimizing compilers (e.g. `-O2`) this can be mis-compiled into garbage; on unaligned platforms it can fault. Wrong length values or a crash.
- **Fix:**
  ```cpp
  int32_t parse_len(const uint8_t* p, size_t avail) {
      if (avail < 4) throw std::invalid_argument("buffer too short");
      int32_t len;
      std::memcpy(&len, p, sizeof(len));   // also fixes alignment
      return len;
  }
  ```
  (If the network byte order matters, also translate endianness explicitly.)

## 2. `add_overflows` — signed overflow evaluated before comparison

- **Location:** `return a + b < a;`
- **Reason:** `a + b` is signed integer overflow, which is UB the moment it occurs — the comparison is never reached in a well-defined way, so even its result is unpredictable. The logic is also wrong for mixed signs: e.g. `a=5, b=-3` computes `2 < 5` → `true` despite no overflow; `a=INT_MAX, b=INT_MIN` would hit the overflow UB path.
- **Consequence:** False positives/negatives and UB; results cannot be relied on.
- **Fix:** Check before adding (or use a builtin):
  ```cpp
  bool add_overflows(int a, int b) {
      return (b > 0 && a > INT_MAX - b) || (b < 0 && a < INT_MIN - b);
  }
  ```
  or `__builtin_add_overflow(a, b, &sum)` (or `std::add_overflow` in C++17? — that's C++17 via `<numeric>`? No: `<numeric>` has it since C++17? It is `std::ranges::` only in C++20; use the explicit form above).

## 3. `display_name` — returns view into a destroyed temporary

- **Location:** `return std::string(it.prefix) + it.suffix;`
- **Reason:** The concatenation produces a temporary `std::string` which is destroyed at the end of the return full-expression; the returned `std::string_view` refers to dead storage. (The whole issue is also why the signature is wrong.)
- **Consequence:** Dangling `string_view` — reading it is UB; typical effects are stale/garbage text or crashes.
- **Fix:** Change the return type to `std::string` (or, if views of pre-existing storage are acceptable, return a view into a stable buffer, e.g. `it.prefix`/`it.suffix`):
  ```cpp
  std::string display_name(const Item& it) {
      return it.prefix + it.suffix;
  }
  ```

## 4. `remove_negatives` — erase-then-increment

- **Location:** in the loop body, `if (*it < 0) v.erase(it);` followed by `++it`
- **Reason:** `v.erase(it)` destroys the element and invalidates `it` (vector's erase returns the next valid iterator, but here it's discarded and `++it` operates on the dangling iterator). Also the iterator it replaces — index semantics get lost, and elements after the erased one may be skipped or double-checked.
- **Consequence:** Use-after-free / UB, crash, and elements never processed.
- **Fix:**
  ```cpp
  for (auto it = v.begin(); it != v.end();) {
      if (*it < 0) it = v.erase(it);   // erase returns the next valid iterator
      else ++it;
  }
  ```

## 5. `rotl` — shift by 32 when r == 0

- **Location:** `return (x << r) | (x >> (32 - r));`
- **Reason:** `r` is allowed to be `0` (comment says `r in [0, 31]`), and then `32 - r == 32`, so `x >> 32` is a shift by an amount ≥ the width of `uint32_t` → UB.
- **Consequence:** Undefined behavior for the legal r=0 input (miscompilation/crash; e.g. with wrap-around on x86 it returns `x` anyway, but not guaranteed).
- **Fix:**
  ```cpp
  uint32_t rotl(uint32_t x, unsigned r) {          // r in [0, 31]
      if (r == 0) return x;
      return (x << r) | (x >> (32 - r));
  }
  ```
  (Equivalently `x >> ((32 - r) & 31)`, which stays well-defined for r == 0.)

## 6. `at_or_default` — clean

- `i >= 0 && static_cast<size_t>(i) < v.size()` then `v[i]` is correct: for non-negative `i` the cast preserves the value, the bounds check holds, and `v[i]` uses a valid index. Returning `-1` on out-of-range is a documented default, not a bug. No defect. (Minor: `static_cast<size_t>(i) < v.size()` is redundant next to `i >= 0` — style, not correctness.)

### Summary

| Function | Defect | Severity |
|---|---|---|
| `parse_len` | aliasing + alignment UB + missing bounds check | high (UB) |
| `add_overflows` | signed-overflow UB + wrong mixed-sign logic | high (UB) |
| `display_name` | dangling `string_view` | high (UB) |
| `remove_negatives` | iterator invalidated before `++it` | high (UB) |
| `at_or_default` | none | — |
| `rotl` | shift-by-32 UB at r == 0 | high (UB) |

All five actual defects are UB/crashes rather than subtle logic errors, so fixing via `memcpy`, explicit bounds/overflow checks, iterators-that-stay-valid, and proper concatenation semantics as shown is the right approach.

### Answer K

# Review: C++17 helper functions

## 1. `parse_len` — `p` dereferenced as `int32_t*`

- **Location:** `*reinterpret_cast<const int32_t*>(p)`
- **Reason / consequence (UB):**
  - **Strict aliasing violation.** The buffer holds `uint8_t` objects; reading it through an `int32_t*` accesses memory as an object of a different type. This is UB regardless of alignment — compilers may assume the `int32_t` read sees the same object as adjacent `uint8_t` reads and optimize accordingly, producing silently corrupted values.
  - **Unaligned access.** "At any offset" means `p` need not be 4-byte aligned; dereferencing a pointer to a type with `alignof 4` at a misaligned address is UB on any platform with alignment requirements (x86 may tolerate it, but it is not portable and not well-defined).
  - **Bounds.** No guarantee that `p` is followed by 4 bytes; an offset near the end of the buffer makes this an out-of-bounds read.
  - **Logic bug (endianness).** Network buffers are big-endian; reading raw bytes as `int32_t` yields host order, so on little-endian hosts the value is byte-swapped (e.g. `0x00000010` → `0x10000000`).
- **Fix:** assemble from bytes (no alignment, no aliasing issue), and make the 4-byte requirement explicit:
  ```cpp
  int32_t parse_len(const uint8_t* p) {   // p must point to at least 4 bytes
      uint32_t v = (static_cast<uint32_t>(p[0]) << 24) |
                   (static_cast<uint32_t>(p[1]) << 16) |
                   (static_cast<uint32_t>(p[2]) << 8)  |
                   static_cast<uint32_t>(p[3]);
      return static_cast<int32_t>(v);     // network (big) endian
  }
  ```
  (Alternatively `memcpy` into an `int32_t` plus `ntohl` — `memcpy` is the standard-sanctioned way to view bytes as another type.)

## 2. `add_overflows` — `return a + b < a;`

- **Location:** `a + b`
- **Reason / consequence (UB):** signed `int` overflow is undefined behavior in C++; when `a + b` actually overflows, the *entire expression* is UB, not just the comparison — the compiler may assume it never happens and optimize the function to `return false` or worse.
- **Logic bug (even if evaluated in two's-complement):**
  - `a + b < a` is true for **any** `b < 0` (e.g. `a = 5, b = -1` → `4 < 5` → reports overflow with no overflow at all) — false positives.
  - Negative overflow is missed (e.g. `a = INT_MIN, b = -1` wraps to `INT_MAX`, and `INT_MAX < INT_MIN` is false) — false negatives.
  - Only positive overflow is detected (when the wrap makes the result smaller than `a`).
- **Fix:** use overflow-free comparisons:
  ```cpp
  #include <climits>
  bool add_overflows(int a, int b) {
      if (b > 0) return a > INT_MAX - b;  // would exceed INT_MAX
      if (b < 0) return a < INT_MIN - b;  // would underflow INT_MIN
      return false;
  }
  ```

## 3. `display_name` — returns a `string_view` of a temporary

- **Location:** `return std::string(it.prefix) + it.suffix;`
- **Reason / consequence (UB on use):** `std::string(it.prefix) + it.suffix` constructs a **temporary** `std::string`; the returned `std::string_view` references that temporary, which is destroyed at the end of the full expression. Any subsequent use of the returned view reads freed memory — a dangling reference. This is the classic "return a view into a temporary" bug.
- **Fix:** return the owned string by value:
  ```cpp
  std::string display_name(const Item& it) {
      return std::string(it.prefix) + it.suffix;
  }
  ```
  If a `string_view` must be returned, the composed string has to live in a `static` or in an `Item`/caller-owned storage — the function as written cannot satisfy that contract.

## 4. `remove_negatives` — erase while iterating

- **Location:** `if (*it < 0) v.erase(it);` followed by `++it`
- **Reason / consequence (UB):** `v.erase(it)` invalidates `it` (and all iterators after it). The loop's `++it` then increments an invalid iterator — UB. In practice only the first negative element is reliably removed and subsequent behavior is unspecified; the loop may skip elements, double-remove, or crash.
- **Fix:** use the erase-remove idiom, or advance to the returned iterator:
  ```cpp
  #include <algorithm>
  void remove_negatives(std::vector<int>& v) {
      v.erase(std::remove_if(v.begin(), v.end(),
                             [](int x) { return x < 0; }), v.end());
  }
  ```
  or
  ```cpp
  for (auto it = v.begin(); it != v.end(); )
      if (*it < 0) it = v.erase(it);
      else ++it;
  ```

## 5. `at_or_default` — actually safe

- **Location:** the whole function
- **Reason / consequence:** no defect. The `static_cast<size_t>(i)` is only evaluated when `i >= 0` thanks to short-circuiting, so the negative→huge-`size_t` conversion never happens, and `v[i]` is only evaluated in range. `int`→`size_t` conversion in that branch is lossless.
  - *Caveat (design, not a bug):* the sentinel `-1` may be a legitimate element value; callers can't distinguish "not found" from "element is -1". Consider `bool at_or_default(const std::vector<int>&, int, int& out)` or `std::optional<int>`.

## 6. `rotl` — shift by 32 when `r == 0`

- **Location:** `x >> (32 - r)`
- **Reason / consequence (UB):** the documented contract is `r ∈ [0, 31]`, so `r == 0` is in domain; then `32 - r == 32`, and shifting a 32-bit value by 32 or more is undefined behavior in C++ (shift count must be `< width`). At `r == 0` the function should simply return `x`.
- **Fix:**
  ```cpp
  uint32_t rotl(uint32_t x, unsigned r) {
      r %= 32;                       // also hardens against r >= 32
      if (r == 0) return x;
      return (x << r) | (x >> (32 - r));
  }
  ```
  (Equivalent one-liner: `return (x << r) | (x >> (r ? 32 - r : 0));` since `x | x == x` when `r == 0`.)

---

**Summary:** 5 of 6 functions contain real defects — `parse_len` (aliasing + unaligned read + endianness), `add_overflows` (signed overflow UB + wrong direction detection), `display_name` (dangling `string_view`), `remove_negatives` (iterator invalidation UB), `rotl` (shift-by-32 UB at `r == 0`). `at_or_default` is correct as written.

### Answer L

**Defects in the helper functions**

| Function | Defect | Location | Why it’s a problem | Consequence | Suggested fix |
|----------|--------|----------|--------------------|-------------|--------------|
| `parse_len` | Unaligned pointer dereference & endianness mis‑interpretation | line 1 | `p` can point to *any* byte of a network buffer.  `reinterpret_cast<const int32_t*>(p)` may not be 4‑byte aligned; dereferencing such a pointer invokes **undefined behaviour**.  In addition, raw `int32_t` read keeps the buffer’s native byte order, while network buffers are big‑endian. | Crashes on architectures that forbid unaligned access; wrong length value on big‑endian hosts. | ```cpp
int32_t parse_len(const uint8_t* p) {
    uint32_t tmp;
    std::memcpy(&tmp, p, sizeof(tmp));          // safe copy, no alignment issue
    return static_cast<int32_t>(ntohl(tmp));    // convert network → host order
}
``` |
| `add_overflows` | Uses signed addition that can overflow → **UB**; logic only detects a *positive* overflow. | line 5 | In C++ signed overflow is undefined; the test `a + b < a` only catches one case (a + b wrapped to a smaller value). | Undefined behaviour can manifest as a crash or completely wrong result. | ```cpp
bool add_overflows(int a, int b) {
    using T = std::int64_t;
    T sum = static_cast<T>(a) + static_cast<T>(b);
    return sum > std::numeric_limits<int>::max() ||
           sum < std::numeric_limits<int>::min();
}
``` |
| `display_name` | Returns a `std::string_view` that refers to a *temporary* `std::string`. | line 9 | The temporary string is destroyed at the end of the return statement, leaving the `string_view` dangling → **UB**. | Any use of the returned view yields garbage or a crash. | Prefer returning a `std::string`.  If a view is required, keep the buffer alive elsewhere.  ```cpp
std::string display_name(const Item& it) {
    return std::string(it.prefix) + it.suffix;
}
``` |
| `remove_negatives` | Iterator invalidation & element skipping. | lines 13–16 | `v.erase(it)` invalidates `it`. The loop then increments it again, potentially skipping elements or accessing past‑end. | Elements may be missed, vector size inconsistent, or UB. | ```cpp
void remove_negatives(std::vector<int>& v) {
    for (auto it = v.begin(); it != v.end(); ) {
        if (*it < 0)
            it = v.erase(it);  // returns iterator to the next element
        else
            ++it;
    }
}
```  (or `v.erase(std::remove_if(v.begin(), v.end(), [](int x){return x<0;}), v.end());`) |
| `at_or_default` | No defect – safe for signed indices. | line 20 | The signed index is checked against `0` before casting to `size_t`, so no UB occurs. | – | – |
| `rotl` | Shift by 32 when `r == 0` → **UB**. | line 23 | Shifting a 32‑bit value by the full width is undefined. | Undefined behaviour; could return garbage. | ```cpp
uint32_t rotl(uint32_t x, unsigned r) {
    r &= 31;                     // normalise to [0,31]
    return r == 0 ? x : (x << r) | (x >> (32 - r));
}
``` |

**Summary of fixes**

* Use `memcpy` + `ntohl` for unaligned, network‑ordered reads.
* Avoid signed overflow by performing 64‑bit arithmetic or compiler intrinsics.
* Never return a `string_view` that points to a temporary; return a `std::string` instead.
* Properly manage iterator returned by `erase` or use `remove_if`.
* Guard rotation shifts against a 0‑radix to avoid shifting by the word size.
