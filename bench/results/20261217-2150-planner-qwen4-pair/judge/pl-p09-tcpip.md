# Task pl-p09-tcpip

## Prompt

Plan a minimal userspace-capable TCP/IP stack for a hobby OS using a virtio-net device in QEMU. Order the
work so that something is testable early, and name the hard parts.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. virtio-net driver first: virtqueues, descriptor rings, feature negotiation, interrupts/polling
2. Bottom-up order: Ethernet, ARP, IPv4, ICMP echo (first testable milestone), then UDP, then TCP
3. TCP state machine with retransmission timers, sliding window and sequence wraparound
4. Buffer management (packet buffers, zero-copy considerations) and socket API exposed to userspace
5. Testing with QEMU user/tap networking, pcap captures and interop against a Linux host
6. Mentions checksum offload/validation and MTU/fragmentation handling (or explicitly defers it)

## Answers

### Answer A

Empty workspace, so here's the plan standalone. Goal: a minimal, userspace-capable TCP/IP stack (IPv4, ARP, ICMP, TCP, UDP) driven by a virtio-net device in QEMU, built so it's testable at every stage.

## Architecture (keep it small)

```
app / socket API (BSD-ish subset: socket, bind, listen, accept, connect, send, recv)
   ↑
transport: TCP + UDP (tiny)
   ↑
IP: IPv4 (fragmentation reassembly in, no out)
   ↑
link: ARP cache + virtio-net driver (single TX/RX queue, one vCPU)
   ↑
memory: fixed-size mbuf pool (no heap in datapath)
```

Deliberate exclusions for v1: IPv6, IGMP, TCP SACK/TIME-WAIT extensions beyond the minimum, routing (single default gateway), checksum offload. Checksums computed in software — QEMU's default virtio-net won't silently save you here.

## Build order (each stage has an observable test)

**Stage 0 — virtio-net driver (testable against nothing else)**
- Map the virtio PCI BAR, negotiate `VERSION_1`, feature bits (reject offloads except `VIRTIO_NET_F_MAC`), set up one virtqueue pair.
- RX: pre-post a ring of buffers, handle device-writes and kick the ISR. TX: copy into a descriptor, kick.
- **Test:** in QEMU with `-netdev user` (SLIRP), read your own MAC register and — via the trick below — prove the device works with no stack at all.

  *Early-testability trick:* point QEMU at `-netdev user,id=n0,hostfwd=tcp::5555-:23` and just count interrupts / dump received Ethernet frames to the console. Even simpler: QEMU's user-mode net responds to ARP; send a raw ARP request and watch SLIRP reply. That validates PCI probing, DMA, and interrupts before a single protocol byte exists.

**Stage 1 — ARP**
- Request/reply cache with a timeout.
- **Test:** `ping` from the host through SLIRP isn't possible yet, but you can assert you resolve the SLIRP gateway (`10.0.2.2`) from the guest. Print ARP cache state — first real "network works" moment.

**Stage 2 — IP (outbound + inbound dispatch)**
- Build/parse IPv4 headers, checksum, demux by protocol to ARP/ICMP/UDP/TCP. **No TCP yet.**
- **Test:** respond to host pings via ICMP echo. QEMU user net lets you ping *out* (10.0.2.2) and the host can ping your guest via `hostfwd`. That's bidirectional proof.

**Stage 3 — UDP**
- Minimal PCB table, checksum.
- **Test:** host sends a UDP packet via `hostfwd=udp::6666-:6666`; guest echoes it. If the echo arrives, your entire inbound path (interrupt → mbuf → IP → demux → socket) is correct.

**Stage 4 — TCP (the long one, sub-phase it)**
- 4a. Connection open: SYN/SYN-ACK/ACK, fixed window, no options.
  **Test:** telnet from host via `hostfwd=tcp::8888-:23` against a dumb echo server.
- 4b. Data path: sequence numbers, retransmit timer, in-order delivery to the socket buffer, ACKs.
- 4c. Close: FIN handshake, plus minimal TIME-WAIT.
- 4d. Hardening: retransmission backoff, PMTU clamping (use 576, never assume 1500 works end-to-end), slow-start (even a trivial one).
- **Test:** file transfer (`nc` a 1 MB file) — exercises retransmit and window behavior.

**Stage 5 — Socket layer polish**
- `select`/`poll`, non-blocking mode, backlog queue for `accept`.

## The hard parts (ranked)

1. **TCP state machine correctness under loss.** The bugs are in retransmit, duplicate ACKs, and packets that arrive after close. Mitigation: write the state machine as a pure table (state × event → action) so it's unit-testable on the host *before* it runs in the OS. This is where hobby stacks die.
2. **Virtio DMA correctness.** Cache coherency is usually fine in QEMU TCG/KVM, but buffer ownership bugs (writing to a descriptor the device still owns, or not handling the used-ring wrap) produce corruption that looks like protocol bugs. Mitigation: strict debug counters — every posted buffer accounted for; assert on ring index math.
3. **Timer management in a hobby kernel.** Retransmit timers, ARP timeouts, TIME-WAIT. If your OS has no tick-based scheduler hooks yet, build a tiny timer wheel early (Stage 1, not Stage 4).
4. **Interrupt/softirq discipline.** Do minimal work in the ISR (move mbufs to a queue, set a flag), process in a deferred context. Getting this wrong causes deadlocks under load. For v1, processing inline in the ISR is acceptable if you're single-core — just know the ceiling.
5. **QEMU user-net (SLIRP) quirks.** It won't let you ping arbitrary hosts, has a fixed 10.0.2.x subnet, and drops some TCP edge cases (e.g., certain RST patterns) that real networks handle. Don't chase SLIRP ghosts — validate TCP against a second QEMU with `-netdev socket` bridging two guests if behavior gets suspicious.

## Practical setup notes

- QEMU: `-device virtio-net-pci,netdev=n0 -netdev user,id=n0,hostfwd=tcp::2222-:22`
- Keep one TX queue and 64 RX descriptors to start; grow later.
- Test harness idea: run the TCP state machine as a host-side build (same C files, a `#ifdef OS` shim for timers/memory) so you can fuzz it with packet scripts long before QEMU boots. That single decision removes most of the pain in hard part #1.

### Answer B

Empty workspace, so this is a greenfield plan. Here's the ordering and the hazards.

# Minimal userspace-capable TCP/IP stack: virtio-net on QEMU

## Guiding decision
Run the stack **in userspace** as a process, with the kernel providing only:
- an Ethernet device abstraction (a tap-style interface or a mmap'd virtio ring),
- raw packet send/receive (e.g., `sendto`/`recvfrom` on a raw socket, or a custom driver interface via mmap + interrupts/fd).

This keeps the stack debuggable (gdb, printf, core dumps), lets you iterate without rebooting, and defers all kernel-side complexity. "Userspace-capable" then means: the stack works end-to-end for TCP/UDP/ICMP without any kernel networking.

## Phase ordering (each phase produces something testable)

**Phase 0 — virtio-net driver (kernel or hypervisor glue)**
- Implement virtqueue setup (one rxq, one txq), descriptor ring management, MSI-X or interrupt via eventfd, MAC address read from config space.
- In QEMU, simplest path: expose the device through a chardev/fd pair or use QEMU's built-in virtio-net with `-netdev tap`/`user` mode; for a hobby kernel, write the PCI virtio driver directly.
- **Testable:** transmit a frame, receive a frame, verify MAC/CRC-less framing with `tcpdump -i tap` on the host. Ping from host into the VM's raw socket.

**Phase 1 — Link + ARP**
- Ethernet frame parse/build (EtherType dispatch), ARP request/reply cache with timeout.
- **Testable:** `ping` from the host to your stack's IP once ARP works. This is the first real milestone — ARP is the make-or-break gate for any IP test.

**Phase 2 — IPv4 + ICMP**
- Header parsing/validation (checksums), fragment reassembly *deferred* (drop fragments, note it), forwarding not needed.
- ICMP echo reply (and optionally destination unreachable).
- **Testable:** `ping` works both directions; `ping -s` payload correctness; bad-checksum packets dropped.

**Phase 3 — UDP**
- Demux by port, checksums, socket table.
- **Testable:** host `nc -u` ↔ your UDP echo server. Fastest way to validate the whole rx/tx path with a connectionless protocol — do this before TCP.

**Phase 4 — TCP**
- This is the big one. Build incrementally:
  1. State machine skeleton (LISTEN → SYN_RECEIVED → ESTABLISHED → FIN_WAIT/CLOSE), no timers yet.
  2. Sequence/ACK arithmetic, window scaling, retransmission timer, fast retransmit.
  3. Then polish: SACK, delayed ACKs, Nagle (optional), keepalives.
- **Testable:** `curl`/`nc` to a tiny HTTP server; `ping` under loss via `tc netem` on the host tap.

**Phase 5 — Userspace integration**
- Decide the app interface: BSD-ish socket API implemented in your libc (epoll-like readiness over your stack's event loop), or a simpler fd/callback model first.
- **Testable:** run a real userspace binary (e.g., a static busybox-ish http client) over the stack.

## The hard parts (ranked by pain)

1. **TCP retransmission/congestion correctness.** Sequence wrap-around, SYN/FIN consuming sequence numbers, RST handling, and the retransmit timer interacting with RTT estimation are where hobby stacks silently break under loss. Test with `tc qdisc` packet loss/duplication/reordering from day one of Phase 4, not after.
2. **ARP races and caching.** Multiple ARPs in flight, cache expiry during traffic, gratuitous ARP. Subtle but only bites intermittently.
3. **Checksums.** IPv4 header vs. TCP pseudo-header vs. UDP — off-by-one-complement bugs are classic. Compute everything in software first; never trust offload.
4. **virtio queue concurrency.** If the driver is interrupt-driven in the kernel and the stack is userspace, you need a clean ring handoff (mmap'd rings + eventfd, or a simple poll loop). Avoid locking unless profiling demands it — busy-poll first.
5. **Fragment reassembly.** Genuinely hard (overlapping fragments, cache exhaustion). Mitigation: advertise a small MTU (1500 is fine), drop fragmented packets initially, and make "defragment later" an explicit accepted gap.
6. **Buffer management.** Zero-copy is a trap at this stage. One fixed-size mbuf/chain pool, copy everything, optimize later only if needed.

## Deliberate non-goals for v1
IPv6, DHCP (hardcode IP or accept a static config from the bootloader/host), TCP options beyond MSS/WS/SACK, forwarding, routing beyond a default route, checksum offload, TSO. Each is a phase-2+ item.

## Testing infrastructure (build in Phase 0, not later)
- Host-side `tcpdump`/`wireshark` on the tap device — your primary oracle.
- A Python test harness driving QEMU's QMP/serial to run scripted scenarios (ping, UDP echo, TCP transfer, loss injection via `tc`).
- A loopback mode: feed your own tx ring back into rx in-process for unit tests of parsing/state machines without QEMU at all.

The overall arc: **frame → ARP → ICMP → UDP → TCP → socket API**, with lossy-network testing introduced at the TCP phase and unit-testable parsers from day one.

### Answer C

Empty workspace, so this is a greenfield plan. Here it is.

# Minimal Userspace-Capable TCP/IP Stack + virtio-net Plan

## Guiding principle
Get a **byte on the wire, and a byte back**, as early as possible. Everything else (TCP, ARP, UDP) builds on a working transmit/receive loop. Don't write the stack before the driver proves it can move buffers.

## Phase 0 — Environment & test harness (do first, ~1 day)
- QEMU with virtio-net: `-device virtio-net-pci,netdev=net0 -netdev user,id=net0` (user-mode networking gives you free DHCP/NAT, no real LAN needed).
- Make the OS bootable to a userspace shell (or even just a "hello world" + panic handler). **Testable milestone #0: kernel boots, userspace task runs.**
- Add a way to see packets: QEMU can dump to pcap, or run a second tap interface. This is your debugger for everything that follows.

## Phase 1 — virtio-net driver (PCI + virtqueue), TX only first
1. Enumerate PCI bus, find vendor `0x1AF4` device `0x1000` (legacy) or `0x1041` (modern/transitional). Start with **legacy virtio 0.9.5** — the MMIO/PIO register model is simpler and documented; modern PCI BAR + capability discovery is the "modern" rabbit hole.
2. Set up 1 TX virtqueue, 1 RX virtqueue.
3. **Milestone #1: transmit a hand-crafted Ethernet frame** (e.g. all-0xFF destination) and verify with QEMU's packet dump / tcpdump on the host tap. This proves the whole virtqueue + DMA path.
   - Hard part warning: **DMA and cache/memory attributes.** If your OS maps memory differently or you're on ARM, buffers must be DMA-safe. On x86 with a flat identity map you get away with it; know why it works so you don't get bitten later.
4. RX path: post empty buffers, get an interrupt (or poll — **polling is fine and much easier to debug; make interrupt-driven a later optimization**).
   - Hard part: virtio buffer layout (`struct virtq_desc` chaining, `virtio_net_hdr` prepended to each RX buffer). The header is 10/12 bytes and is *not* part of the Ethernet frame — easy to misparse.

## Phase 2 — Minimal IP + ARP (the real first protocol)
You can't ping or do anything useful without ARP.
1. **ARP**: table, request/reply. ~200 lines. Test: ARP to the QEMU gateway (10.0.2.2 in user-mode net) and verify the reply.
2. **IPv4**: header parse/validate, checksum, fragment reassembly can be *skipped* initially (QEMU user-net won't fragment your small packets).
3. **ICMP echo**: implement reply-to-ping.
   - **Milestone #2: host pings the guest, guest replies.** This is the single best early testable goal in the whole project — one command on the host proves the driver, ARP, IP, and ICMP all work.
4. **Static IP config first** (hardcode 10.0.2.15/24, gw 10.0.2.2) before writing DHCP. DHCP is a full UDP client + state machine — defer it.

## Phase 3 — UDP
- UDP checksum + send/recv datagrams. Test: `ping` from guest to host, or a trivial echo server tested with host `nc`.
- Checksums: get IP/ICMP/UDP/TCP checksum right here; a broken checksum is the classic "it almost works" bug. Write a test vector table.

## Phase 4 — TCP (the actual hard part)
- Implement only what you need: **active open, passive open (listen), one segment in flight, no SACK/timestamps/window scaling initially.** You can interoperate with real stacks using just basic state.
- State machine: CLOSED → SYN_SENT → ESTABLISHED → FIN_WAIT → CLOSED. Test against host `nc` and a browser-less curl if you add HTTP later.
- **Retransmission timer + congestion control**: start with *no* congestion control and retransmit-only. It's non-standard but works fine on a QEMU link with no loss. Document that you deferred it.

## Phase 5 — Polish (only after TCP works)
- DHCP client, RX checksum offload negotiation (`VIRTIO_NET_F_CSUM`), multiple RX queues, interrupts instead of polling, TCP window scaling, zero-copy TX.

## Ordering summary (testability-first)
| Milestone | Test |
|---|---|
| 0. Boot to userspace | shell prompt |
| 1. virtio TX frame | QEMU/tap packet dump shows it |
| 2. ARP + ICMP | host `ping` guest works |
| 3. UDP | host `nc` ↔ guest echo |
| 4. TCP | host `nc` connects |
| 5. DHCP/offload | guest self-configures |

## The hard parts, ranked
1. **TCP correctness** — state machine edge cases, retransmit, ordering. Budget 60% of effort.
2. **virtio buffer/DMA handling** — descriptor chains, endianness (`virtio` is little-endian on the wire; swap on big-endian hosts), RX header offset.
3. **Checksums** — incremental vs. full recompute, pseudo-header for TCP/UDP. Silent killer.
4. **Memory management for the stack** — who owns each mbuf/skb, refcounting across the async TX/RX boundary. Plan the buffer pool *before* writing the driver, or you'll rewrite it.
5. **Interrupts vs. polling** — defer interrupts; polling with a timer is far easier to debug and plenty fast for a hobby OS.
6. **Alignment/performance** — unaligned accesses, 64-bit DMA masks. Not a correctness issue on x86 QEMU, but will bite on ARM.

**Biggest advice:** resist writing TCP before milestone #2 (ICMP ping) works end-to-end through the real driver. The driver bugs and stack bugs look identical in logs, and you'll waste a week bisecting the wrong layer.

### Answer D

## Minimal Userspace-Capable TCP/IP Stack for a Hobby OS (virtio-net in QEMU)

### Architecture assumption
"Userspace-capable" here means: the stack provides a **socket API** (or equivalent abstraction) that userland processes can use, rather than being kernel-internal-only. The simplest path is a **monolithic kernel stack with a syscall interface**, where the network stack lives in-kernel but exposes BSD-style sockets via syscalls. (A full userland TCP/IP stack like FBSD's is a much larger project; if you want that, see the "hard parts" note at the end.)

---

### Phase 1 — Virtio-net driver + raw packet I/O (testable day 1)
**Goal:** Send and receive raw Ethernet frames. No IP yet.

1. Enumerate virtio PCI device, find the virtio-net I/O region.
2. Implement virtqueue setup: fill descriptors, kick the queue.
3. Implement RX path: receive buffers, parse `virtio_net_hdr`, hand frames to a ring buffer.
4. Implement TX path: copy frame into a buffer, submit via virtqueue.
5. **Testable milestone:** Ping QEMU's built-in user-mode network or a second QEMU instance with raw frames. Use QEMU's `-netdev user` and test with a raw packet generator in your kernel (or a simple test syscall).

**Why first:** Virtio is well-documented, QEMU makes it trivial to set up, and you can verify the driver works independently of any network protocol.

---

### Phase 2 — Minimal IP layer (testable week 1–2)
**Goal:** Send/receive IPv4 packets. No TCP/UDP yet.

1. Parse incoming IP headers, verify checksum.
2. Implement IP routing: only need "default gateway" and "local subnet" for a hobby OS.
3. Implement ARP (needed for next-hop resolution on Ethernet).
4. Implement ICMP echo request/reply → **now you can ping from your OS**.
5. **Testable milestone:** `ping` from your OS to the QEMU gateway. This is your first real network test.

---

### Phase 3 — UDP + sockets syscall interface (testable week 3–4)
**Goal:** Basic socket API, UDP works.

1. Define a minimal socket structure (fd table, protocol dispatch).
2. Implement `socket()`, `bind()`, `sendto()`, `recvfrom()` syscalls.
3. Implement UDP: checksum, port demux, hand off to socket buffer.
4. **Testable milestone:** Write a tiny userland program that sends/receives UDP packets. You can test against a QEMU-hosted UDP echo server or use QEMU's user-mode networking with hostfwd.

---

### Phase 4 — TCP (the long haul, weeks 5–12+)
**Goal:** Reliable byte-stream sockets.

Build incrementally:
1. **TCP state machine skeleton:** CLOSED → LISTEN → SYN_RECEIVED → ESTABLISHED → FIN_WAIT → CLOSED. No retransmission yet.
2. **Segment handling:** Parse TCP header, sequence/ACK numbers, window size.
3. **Handshake:** SYN → SYN-ACK → ACK.
4. **Data transfer:** Send/recv with sequencing, acknowledgment, window flow control.
5. **Retransmission:** Timer-based retransmit, RTO calculation (use a simple fixed initial RTO first, refine later).
6. **Connection teardown:** FIN exchange, TIME_WAIT.
7. **Testable milestones:**
   - Connect to a TCP echo server on the QEMU host (via user-mode net hostfwd).
   - Run a simple HTTP GET (no TLS, just raw HTTP/1.0).

---

### Phase 5 — Userspace polish
1. Non-blocking I/O, select/poll/epoll equivalent.
2. DNS resolution (minimal: `/etc/hosts` + optional UDP DNS client).
3. Socket options (reuseaddr, etc.).
4. Buffer tuning, zero-copy if ambitious.

---

## The Hard Parts (ranked by pain)

| # | Hard Part | Why It Hurts | Mitigation |
|---|-----------|-------------|------------|
| 1 | **TCP retransmission & congestion control** | Timing bugs, RTO calculation, duplicate ACKs, packet loss recovery. This is where most hobby stacks break. | Start with a simple "retransmit after timeout, exponential backoff" — skip full RFC-compliant congestion control (cubic/reno) initially. |
| 2 | **Checksum correctness** | IP and TCP/UDP checksums are easy to get subtly wrong (endianness, pseudo-header for TCP/UDP). | Write a standalone checksum test first. Validate against known-good packets from Wireshark captures. |
| 3 | **Virtio queue synchronization** | Race conditions between RX/TX, buffer management, descriptor wrapping. | Use a single virtqueue per direction (split rx/tx virtqueues as virtio-net does). Be very careful with buffer lifecycle. |
| 4 | **Memory management for packet buffers** | Fragmentation, buffer leaks, mbuf-like chaining. | Use a simple fixed-size buffer pool (slab allocator). Don't over-engineer. |
| 5 | **ARP cache & routing edge cases** | Stale ARP entries, multiple interfaces, subnet mask bugs. | For a hobby OS, a flat "one subnet, one gateway" model is fine. Don't implement full routing tables until later. |
| 6 | **TCP state machine edge cases** | Half-open connections, simultaneous open, reset handling, TIME_WAIT accumulation. | Handle the happy path first. Add edge cases one at a time, testing each with a real peer. |
| 7 | **Interaction with your OS's threading/scheduling** | If your OS has threads, socket I/O needs to integrate with your scheduler. If not, blocking syscalls will stall everything. | Start with polling-based I/O. Add blocking I/O once your scheduler is solid. |

---

## Key Design Decisions to Make Early

- **Byte order:** Virtio is little-endian, network is big-endian. Get your `htons`/`ntohs` right from day one.
- **Buffer ownership:** Decide who owns packet buffers (driver? IP layer? socket layer?) and when they're freed. Use reference counting or clear ownership transfer rules.
- **Interrupt vs polling for virtio:** QEMU virtio-net can use interrupts or polling. Polling is simpler to debug; interrupts are more efficient. Start with polling, add interrupts later.
- **Userspace ABI:** If you want real userspace programs, you need a stable syscall interface. Design this before Phase 3.

---

## Recommended Testing Setup

```bash
# QEMU with user-mode networking (easiest)
qemu-system-x86_64 \
  -netdev user,id=net0,hostfwd=tcp::8080-:80 \
  -device virtio-net-pci,netdev=net0 \
  -drive file=myos.img,format=raw
```

Use `hostfwd` to expose services. Test TCP by connecting from the host to `localhost:8080`. Test UDP with `hostfwd=udp::5353-:5353`.

---

## Summary Timeline

| Phase | Duration | Testable Output |
|-------|----------|-----------------|
| 1. Virtio driver | 1–2 weeks | Raw frame send/receive |
| 2. IP + ARP + ICMP | 1–2 weeks | `ping` works |
| 3. UDP + sockets | 1–2 weeks | UDP echo works |
| 4. TCP | 4–8 weeks | TCP connection + HTTP GET |
| 5. Polish | 2–4 weeks | Multi-threaded userland apps |

**Total: ~3–4 months part-time for a working stack.** The TCP phase is where most of the time goes — budget accordingly.
