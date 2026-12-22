/* Firmware memory map clean-up for a kernel's early boot. Freestanding C17: no libc, no allocation. */
#include <stdint.h>
#define E820_MAX 64
struct e820_entry { uint64_t addr, len; uint32_t type; };   /* type 1 = usable RAM, larger = more restrictive */

/* Rewrite map[0..n) in place and return the new number of entries.
 *  - The result is sorted by address, has no overlaps and no empty entries.
 *  - Where input entries overlap, the largest type wins. Gaps stay gaps.
 *  - Touching ranges of equal type are merged into one entry.
 *  - An entry may end exactly at 2^64 (addr + len == 0 in uint64_t). One that runs past 2^64 is invalid.
 *  - Return -1 and leave the map unchanged if n is negative or above E820_MAX, if any entry with len > 0 is
 *    invalid, or if the result needs more than E820_MAX entries. */
int e820_sanitize(struct e820_entry map[E820_MAX], int n);
