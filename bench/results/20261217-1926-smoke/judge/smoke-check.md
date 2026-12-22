# Task smoke-check

## Prompt

Implement sat_add in src/lib.rs so the tests pass. Keep the tests module.
Return the COMPLETE src/lib.rs in one ```rust code block.

Files given to the model (read them under bench/): fixtures/coder/smoke-add/src/lib.rs

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Uses u8::saturating_add or an equivalent overflow-safe check

## Answers

### Answer A

Automated tests: PASS

```

running 2 tests
..
test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

```rust
/// Saturating add of two u8 values.
pub fn sat_add(a: u8, b: u8) -> u8 {
    a.saturating_add(b)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test] fn small() { assert_eq!(sat_add(2, 3), 5); }
    #[test] fn saturates() { assert_eq!(sat_add(200, 100), 255); }
}
```

### Answer B

Automated tests: PASS

```

running 2 tests
..
test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

```rust
/// Saturating add of two `u8` values.
///
/// Returns the sum of `a` and `b`. If the addition would overflow
/// (i.e. the result is greater than `u8::MAX`), `u8::MAX` (255) is returned.
///
/// # Examples
///
/// ```
/// assert_eq!(sat_add(2, 3), 5);
/// assert_eq!(sat_add(200, 100), 255);
/// ```
pub fn sat_add(a: u8, b: u8) -> u8 {
    // Use checked_add to detect overflow. If overflow occurs, return the max value.
    a.checked_add(b).unwrap_or(u8::MAX)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test] fn small() { assert_eq!(sat_add(2, 3), 5); }
    #[test] fn saturates() { assert_eq!(sat_add(200, 100), 255); }
}
```

### Answer C

Automated tests: PASS

```

running 2 tests
..
test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

```rust
/// Saturating add of two u8 values. (stub — the model replaces this file)
pub fn sat_add(a: u8, b: u8) -> u8 {
    a.saturating_add(b)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test] fn small() { assert_eq!(sat_add(2, 3), 5); }
    #[test] fn saturates() { assert_eq!(sat_add(200, 100), 255); }
}
```
