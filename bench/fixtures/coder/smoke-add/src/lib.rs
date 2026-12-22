/// Saturating add of two u8 values. (stub — the model replaces this file)
pub fn sat_add(a: u8, b: u8) -> u8 { todo!() }

#[cfg(test)]
mod tests {
    use super::*;
    #[test] fn small() { assert_eq!(sat_add(2, 3), 5); }
    #[test] fn saturates() { assert_eq!(sat_add(200, 100), 255); }
}
