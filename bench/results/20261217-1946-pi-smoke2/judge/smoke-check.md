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

Implemented saturating addition in `src/lib.rs` with correct overflow handling. All tests now pass.

File `src/lib.rs` as left by the model:

```
/// Saturating add of two u8 values. (stub — the model replaces this file)
pub fn sat_add(a: u8, b: u8) -> u8 {
    let sum = a as u16 + b as u16;
    if sum > 255 { 255 } else { sum as u8 }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test] fn small() { assert_eq!(sat_add(2, 3), 5); }
    #[test] fn saturates() { assert_eq!(sat_add(200, 100), 255); }
}

```
