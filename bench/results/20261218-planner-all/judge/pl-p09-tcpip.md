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

### Answer B

No file-creation tool is available in this session, so I'll present the plan directly rather than writing a file. Here is the plan.

---

# A Minimal Userspace-Capable TCP/IP Stack for a Hobby OS (virtio-net in QEMU)

## Design principles that drive the ordering

1. **Userspace first, kernel optional.** Everything runs in userspace (like a userspace NIC driver). The kernel's only job is to hand your process a way to talk to the device. This keeps the stack portable and testable with standard tooling.
2. **One device type, one wire format.** Commit to **virtio-net (legacy or v0.1.0 / modern)** and **ethernet-over-VLAN 802.1q is out of scope**. If it works on virtio-net in QEMU it works on real hardware later.
3. **Test against the outside world as soon as a single byte flows.** The milestone order is built so each layer is exercisable by an external tool (tshark/`tcpdump`, `nc`, `curl`, ping) *before* you add the layer above it.
4. **Deterministic, polling driver.** No interrupts at first. Poll the virtio queues; add MSI-X interrupts only when you actually need throughput.

---

## The stack, in layers (bottom → top)

```
 ┌───────────────────────────────────────────────┐
 │  Application  (nc / curl / a tiny server)       │  userspace
 ├───────────────────────────────────────────────┤
 │  TCP  (segments, seq/ack, retrans, windows)     │  the hard part
 ├───────────────────────────────────────────────┤
 │  IPv4  (addr, fragmentation, header checksum)   │
 ├───────────────────────────────────────────────┤
 │  ARP  (L2 <-> L3 mapping)                       │
 ├───────────────────────────────────────────────┤
 │  DHCP (optional; static IP is fine early)       │
 ├───────────────────────────────────────────────┤
 │  virtio-net driver + ring/mmap                  │  the other hard part
 ├───────────────────────────────────────────────┤
 │  Transport: /dev/virtio-ports or vhost or memfd │  kernel interface
 └───────────────────────────────────────────────┘
```

---

## Ordered milestones (each ends in something testable)

### Milestone 0 — Boot + talk to the kernel (testable: a `printk`)
- Pick the toolchain and how a userspace process accesses a device in QEMU. **Recommended path: run the stack in userspace against `/dev/virtio-*`** or against a **`memfd`/`/dev/shm` region** that the guest reads via a character device, OR use **vhost-user** (a userspace-virtio bridge over a unix socket) which is by far the easiest to get working on real hosts.
- Decision to record: **vhost-user** (easy, loses kernel isolation, great for hobby) **vs** **`/dev/virtio-ports`/`/dev/vhost-*`** (closer to real) **vs** an **enclaved/polling char device** you write yourself.
- **Testable artifact:** a program that prints a line to the host console.

### Milestone 1 — virtio-net driver: send one packet you can see on the host (testable: `tcpdump` sees it)
- Implement the **virtio 1.x device + queue model**: device registers, **feature negotiation**, **queue setup**, **descriptor rings**, **avail ring**, **used ring**, and the **kick/notification** write.
- **Memory**: contiguous or **paginated (scatter-gather) buffers**. Start contiguous (simplest), add scatter-gather when you need large RX buffers.
- **Testable artifact:** your program queues one ethertype-0x0800 packet; `tcpdump -i any` on the host shows it. *This proves the whole device path works end of end.*

### Milestone 2 — RX path + a raw IP echo (testable: `ping` or a UDP echo from host)
- Drive the **used ring**, refill RX descriptors, build an `io_uring`/`poll` loop over the queue.
- Parse the minimal IPv4 header, compute/verify **header checksum**.
- **Testable artifact:** host `ping`s your configured guest IP and you answer ICMP echo; or a host UDP echo works. This is your first real "packets flow both ways" proof.
- At this point you already have a working **UDP** for free — expose it and let `nc` talk to you.

### Milestone 3 — ARP (testable: guest appears on host `arp -a`)
- Answer ARP requests for your IP, resolve the host's MAC for outbound packets.
- This is small and self-contained; do it right after RX works.

### Milestone 4 — DHCP (only if you want an address automatically)
- BOOTP/DHCP client, parse option fields, renew. **Defer** — static IP gets you to TCP faster.

### Milestone 5 — TCP (the hard part, see below) (testable: `curl http://guest/`)
- Implement a **single connection** first: state machine, sequence numbers, dup-acks, **retransmission timer (RTO)**, **zero/window probing**, basic **receive buffering and acks**.
- Add a **minimal send/recv socket API** (`socket/connect/send/recv`) operating on your connection table.
- **Testable artifact:** `curl http://10.0.2.100/` (or your chosen IP) against your tiny web server, or a TCP ping (`nc -v guest 1234`).

### Milestone 6 — Robustness & a second connection (testable: load with a real client)
- Retransmission under loss, out-of-order reassembly, selective acks, keep-alives, `TIME_WAIT`/`CLOSE_WAIT` cleanup, **multiple concurrent connections**, port handling, SYN cookies-ish handling for stray SYNs.

### Milestone 7 — Polish
- **MSI-X/queue interrupts** for throughput, multiple RX queues, TCP options (window scale, SACK), IPv6 if you want it, and a proper build system.

---

## The two hard parts — named explicitly

### 1. The virtio-net transport (device + queue model)
Why it's hard: it's a precise, stateful, shared-memory **handshake protocol** between you and QEMU's emulation.
- **Feature negotiation** and version differences (legacy `0x1` vs modern `v0.1.0` — big endianness and descriptor-format differences).
- Correct **descriptor / avail / used ring** bookkeeping and **notification writes** (getting the "kick" wrong is the single most common reason your first packet never leaves).
- **DMA memory management**: pinning buffers, scatter-gather lists, `iovec` mapping, and avoiding double-free / double-use of descriptors.
- Queue size, batching, and backpressure (when you stop refilling RX fast enough).

### 2. TCP
Why it's hard: it is a large, exception-heavy finite-state machine with timing and concurrency.
- The **retransmission / RTO timer** and **dup-ack handling** — get these wrong and you either stall forever or retransmit needlessly.
- Correct **window management**, **zero-window probing**, and **flow control** on the send side.
- **Concurrency**: a connection table, per-connection timers, and correct teardown (`FIN`/`ACK` ordering, `TIME_WAIT`, half-open sockets).
- Edge cases: out-of-order segments, reordering, overlapping data, and the many states between `ESTABLISHED` and `CLOSED`.

> **Rule of thumb:** virtio-net will bite you once (Milestone 1–2); TCP will bite you many times (Milestone 5–6). Budget most debugging time there.

---

## Suggested host-side test harness
- `tcpdump`/`tshark` on the QEMU user-mode tap or bridge for every milestone.
- `nc`, `ping`, and a real `curl` as clients — these are your correctness oracle.
- A tiny local web server on the host to confirm `curl http://guest/` works.

## Recommended concrete choices (to reduce decisions)
- **Transport:** **vhost-user over a unix socket** first (fastest to green), then port to a real `/dev/vhost-*` or polling char device once the stack is right.
- **Buffer model:** contiguous → scatter-gather.
- **Networking:** IPv4 + ARP + static IP; DHCP optional.
- **First real protocol:** UDP (Milestone 2) then TCP single connection (Milestone 5).

Want me to turn any milestone into a concrete file layout / code skeleton (e.g., the virtio-net descriptor ring structures, or the TCP state machine skeleton)?

### Answer C

This plan outlines a staged approach to building a minimal TCP/IP stack for a hobby OS, prioritized by "testability" so you can verify progress at every step.

### Development Roadmap

#### Phase 1: The Plumbing (Virtio-net & Ethernet)
*Goal: Move raw bytes from your OS to the host.*
1.  **Virtqueue Implementation:** Implement the descriptor, available, and used ring structures required by the Virtio spec.
2.  **Virtio-net Driver:** Initialize the device, handle the device/driver notify mechanisms, and manage packet buffers.
3.  **Ethernet Layer:** Implement basic Ethernet frame parsing (MAC addresses, EtherType).
4.  **Testable Milestone:** **The "Raw Packet" Test.** Send a dummy Ethernet frame from your OS and use `tcpdump` on your host machine (via a tap interface or QEMU's bridge) to confirm the bytes actually arrive.

#### Phase 2: The Reachability Test (IPv4 & ICMP)
*Goal: Establish basic IP-level communication.*
1.  **ARP (Address Resolution Protocol):** Implement ARP to map IP addresses to MAC addresses (essential for finding the gateway).
2.  **IPv4 Layer:** Implement IPv4 header parsing and construction, including checksum calculation (crucial!).
3.  **ICMP Implementation:** Implement the minimum required for Echo Request and Echo Reply.
4.  **Testable Milestone:** **The "Ping" Test.** Successfully `ping` the host machine or another device on the network from your OS.

#### Phase 3: The Datagram Test (UDP)
*Goal: Implement connectionless transport.*
1.  **UDP Layer:** Implement UDP header parsing/construction.
2.  **Basic Socket Interface:** Create a minimal internal API to send/receive UDP packets.
3.  **Testable Milestone:** **The "UDP Echo" Test.** Use a simple UDP echo server on your host to send and receive a string from your OS.

#### Phase 4: The Stream Test (TCP)
*Goal: Implement connection-oriented transport (the heavy lifting).*
1.  **TCP State Machine:** Implement the core states: `LISTEN`, `SYN_SENT`, `SYN_RECEIVED`, `ESTABLISHED`, `FIN_WAIT`, etc.
2.  **Sequence & Ack Management:** Implement sequence numbers, acknowledgment numbers, and window sizes.
3.  **Retransmission Logic:** Implement timers to resend packets that haven't been acknowledged.
4.  **Testable Milestone:** **The "Handshake" Test.** Successfully complete a TCP 3-way handshake with a host service (like `nc -l 8080`).

#### Phase 5: Userspace Integration
*Goal: Make the stack usable for applications.*
1.  **Socket API:** Implement a standard-ish API (`socket`, `bind`, `connect`, `send`, `recv`).
2.  **Buffer Management:** Implement a mechanism to pass data from the driver to the stack, and finally to the userspace application.
3.  **Testable Milestone:** **The "Hello World" Test.** A userspace program that connects to a TCP server and prints a received message.

---

### The "Hard Parts"

1.  **TCP Robustness:** Implementing a TCP state machine that doesn't hang or crash when encountering out-of-order packets, lost segments, or unexpected FIN/RST packets is notoriously difficult.
2.  **Efficient Buffer Management:** In a userspace stack, the "Copying Problem" is real. Moving data from the Virtio ring $\rightarrow$ Kernel/Driver $\rightarrow$ Stack $\rightarrow$ Userspace can destroy performance. Implementing zero-copy (or near zero-copy) via shared memory is a major architectural challenge.
3.  **Checksumming Performance:** Calculating IP, TCP, and UDP checksums for every packet is CPU-intensive. You'll eventually need to optimize this (perhaps via hardware offloading if Virtio supports it).
4.  **Concurrency & Asynchrony:** Network interrupts/notifications happen asynchronously. Managing the race conditions between a packet arriving in the driver and a userspace thread calling `recv()` requires careful locking or lock-free design.
5.  **ARP/Neighbor Cache Management:** Handling the lifecycle of the ARP cache (timeouts, refreshing entries, handling conflicting MACs) is a frequent source of "ghost" networking bugs.

### Answer D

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

### Answer E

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

### Answer F

Workspace is empty — this is a greenfield design question. Here's the plan.

# Minimal userspace TCP/IP stack for a hobby OS (virtio-net + QEMU)

## Goal & constraints
- Stack runs **in userspace** as a normal process. The kernel only does: expose virtio MMIO, map physically contiguous memory, and provide a kick/interrupt path.
- **IPv4 only**, no IPv6, no dynamic config (static IP), no fragmentation (rely on MTU), no multiqueue.
- Prefer **polling** over interrupts first — it removes the hardest plumbing.
- Every milestone has a **testable artifact** you can observe in QEMU or on the host.

---

## The kernel↔userspace contract (define first, ~1 day)

This is the single design decision everything hangs on.

1. **Device discovery**: kernel parses ACPI/DT, finds `virtio-mmio` (legacy, easiest) or `virtio-pci`. Exports to userspace: MMIO base + size, guest-physical addresses (GPAs) of the device.
2. **Memory**: kernel reserves a contiguous region at boot (e.g. 4 MB) and `mmap`s it read/write into the stack process. The stack builds the **descriptor rings + packet buffers inside this region**, so descriptors contain GPAs the device can DMA to directly (no IOMMU). This is the crux of "userspace-capable."
3. **Notification**: kernel exposes an `ioctl(mmap_kick)` that writes the virtio queue-notify register. Stack polls by calling it, or kernel forwards a signal. Start with polling.
4. **No syscalls** beyond mmap/ioctl. The whole stack is one process.

> Test: kernel boots, maps the region, userspace reads `VIRTIO_NET_F_MAC` from config space and prints the MAC. **First observable success.**

---

## Ordered milestones

### M1 — virtio-net probe & queue setup *(testable: MAC printed)*
- Negotiate features (keep minimal: `MAC`, `STATUS`; skip offloads).
- Allocate RX + TX virtqueues, fill descriptor rings, enable via `DRIVER_OK`.
- Verify ring indices behave (write/read MMIO registers).

### M2 — Single-frame TX/RX *(testable: tcpdump on host tap sees the guest's frame)*
- Allocate a descriptor, write a dummy Ethernet frame, advance avail ring, kick.
- Receive path: post receive buffers, poll used ring, read a frame.
- **Hard part #1 lands here** (see below).
- Test: `tcpdump -i <tap>` on host shows the guest MAC. Round-trip a frame by echoing it back in QEMU user-net if no tap.

### M3 — Ethernet + ARP *(testable: host pings guest, guest replies — needs IP, so do M4 together; ARP alone testable by host ARP request → guest reply)*
- Build/parse Ethernet headers (handle padding to 60 bytes).
- ARP request/reply + cache.
- Test: host `arp -d` then `ping` guest → guest's ARP reply appears in host `arp -a`.

### M4 — IPv4 + ICMP echo *(testable: `ping` guest ↔ host both ways)* — **the big "first connectivity" milestone**
- Static IP/subnet/gateway. IP header parse/build, checksum, ICMP echo request/reply.
- Test: bidirectional `ping` succeeds. This proves the whole DMA path, addressing, and checksums.

### M5 — UDP *(testable: host UDP → guest echo server)*
- Minimal UDP, port handling, checksum (verify it's optional-but-correct).
- Test: `nc -u` both directions.

### M6 — TCP *(testable: `nc`/`curl` to guest echo/HTTP server)*
- This is the bulk of the work. Implement:
  - Handshake (SYN/SYN-ACK/ACK), FIN teardown.
  - Sequence/ACK numbering, retransmission timer, RTO.
  - Receive window / flow control.
  - Out-of-order reassembly, segment reassembly on RX.
  - Segmentation on TX (split to MSS).
- Test: host `curl` to a tiny guest HTTP server; then `nc` bulk transfer.

### M7 — Hardening *(testable: sustained traffic, checksum offload toggle)*
- Handle edge cases: small MTU, reordering, checksum offload feature, larger buffers.

---

## The hard parts (named)

1. **Userspace DMA / memory ownership.** Without an IOMMU, virtio descriptors carry **guest physical addresses**. The stack's buffers must be physically contiguous and their GPAs exposed to the userspace process. Most hobby OSes don't map physical memory into userspace — you must add a kernel mechanism that hands out GPAs for a reserved region. This is the #1 reason "userspace virtio" fails; solve it in M1/M2.

2. **Virtio ring mechanics + memory barriers.** Descriptor chaining, avail/used index ordering, and **compiler/CPU memory barriers** so the device sees writes before the kick. Getting this wrong yields silent hangs that look like "no packets." (M2)

3. **Cache/DMA coherence** if the platform caches DMA memory — use non-cached mapping or explicit flush/invalidate. (M2)

4. **TCP retransmission + timers.** A single timer wheel, RTO backoff, and correct seq/ack handling. This is the largest single chunk of code and the most bug-prone. (M6)

5. **TCP flow control & reassembly.** Advertised window, shrinking windows, out-of-order segments, and reassembly buffers. Easy to "work" in tests and fail under load. (M6)

6. **Checksums.** IP, ICMP, TCP, UDP pseudo-header. A subtle bug here makes everything silently drop. (M4/M5/M6)

7. **Interrupt vs. polling in userspace.** Polling is simplest; if you want interrupts you need a signal/eventfd path from kernel to the stack process. Defer to M7. (Hard, optional)

8. **Ethernet padding & MTU.** Frames <60 bytes need padding; TCP must respect MSS. (M3/M6)

---

## Recommended QEMU test harness (set up once, before M1)

```
qemu-system-<arch> ... \
  -netdev tap,id=n0,ifname=tap0,script=no,downscript=no \
  -device virtio-net-device,netdev=n0,mac=52:54:00:12:34:56
```
- Host side: `tcpdump -i tap0`, `ping`, `arp`, `nc` give you instant feedback per milestone.
- Keep a **static IP** on both sides (e.g. guest `10.0.0.2/24`, host `10.0.0.1/24`).

---

## Suggested ordering rationale (why something is testable early)

The trap is writing the full stack before the hardware works. Instead: **hardware first (M1–M2), then the simplest protocol that proves end-to-end connectivity (M3–M4, ICMP/ARP), then UDP, then TCP.** By M4 you have a working, pingable network stack; everything after is incremental. The userspace DMA contract (M0) is front-loaded because it's the one decision that's expensive to retrofit.

Want me to scaffold the kernel-side mmap/ioctl interface and the virtio ring layout as actual code next?

### Answer G

There's no write tool in this environment (only read/grep/find/ls), so the plan will live in this response rather than a committed file. Here it is.

# Minimal userspace-capable TCP/IP stack (virtio-net in QEMU)

## Goal and shape

A small hobby OS where **the entire TCP/IP stack runs in a userspace process**, and the kernel does exactly three things: bring up the machine, drive a virtio-net device, and expose a raw packet-I/O ABI to userspace.

- Target: 64-bit aarch64 on `-machine virt`, booting a flat ELF via QEMU `-kernel`.
- Device: `virtio-net-device` (virtio-mmio). Avoiding PCI/config-space is the single biggest simplification. (An x86_64 + `virtio-net-pci` port is possible later but is not needed for v1.)
- Serial console: pl011 UART (QEMU `-serial`).
- Ordering principle: every phase ends with something visible outside the guest — host packet capture, a host TCP echo server, or a marker line on serial — before moving on.

## Architecture decision

**Kernel = dumb NIC + syscall boundary. Userspace = ARP / IPv4 / ICMP / UDP / TCP.** This is the "userspace-capable" part: the stack is a normal userspace binary, testable with the same techniques as any other program, and a crash in the networking stack cannot take down the OS. Do not start by implementing a kernel TCP stack — it is the most tangled thing to build and the least reusable.

Non-goals (explicit): IPv6, DHCP, DNS, fragmentation, congestion control beyond a basic fixed-window/RTO approach, TSO/GSO, kmods, multitasking. One cooperative task first; blocking-style IPC.

## Phase 0 — Repo, build, QEMU harness (day 1)

- Bare-metal skeleton: linker script, ELF64, UART driver, `main()`, QEMU launch script.
- `run.sh`: launches QEMU with `-serial file:serial.log`, `-netdev dump,file=dump.pcap`, waits, greps a marker. Every later milestone reuses this harness and gains its own marker.
- **Milestone 0 (testable):** `hello from kernel` appears on the serial log. Also `qemu -device virtio-mmio-device` availability confirmed.
- Hard parts already present: toolchain pinning (freestanding GCC/Clang), ELF layout, device-tree assumptions, making sure QEMU's default feature set is understood before you depend on it.

## Phase 1 — Virtio framework (testable at the descriptor level)

- Enumerate virtio-mmio device (device ID / status), do the **legacy device-init → modern feature negotiation** dance, pick a *minimal feature set*: MAC (VIRTIO_NET_F_MAC) and nothing else — no `MRG_RX`, no `CSUM` offloads, no `GUEST_CSUM`.
- Create one TX queue and one RX queue, sizes 8–16, in DMA-able contiguous memory (static/identity-mapped buffers, or a small fixed allocator).
- `AVAIL`/`USED` rings, descriptor tables, memory barriers everywhere (virtio is little-endian and the used ring is the classic bug source). **Poll, don't interrupt yet.**
- **Milestone 1 (testable):** guest prints "virtio-net found, queues created"; serial log confirms. (No packets yet — this proves the ring mechanics work.)
- **Hard part — ring correctness.** Descriptor ownership, used-ring wrap, barriers, endianness, buffer lifetime. This is where 80% of virtio bugs live and it's the first thing to get right.

## Phase 2 — Path out and back through the wire (testable against host)

- TX path: build an Ethernet frame (static guest MAC; static IP), write it to a TX descriptor, reclaim via the used ring.
- RX path: read the used ring, validate frame, refill the RX descriptor.
- Early traffic that requires no networking logic: **send a fixed ARP/ICMP-like frame** and confirm it lands on the host with the dump netdev. Then send an ICMP echo request.
- **Milestone 2 (testable):** host captures guest-sent frames in `dump.pcap`; ICMP request visible; then an ICMP reply arrives and is received by the guest (ping works from the pre-userspace kernel — still arguably the first userspace-independent proof of the whole NIC path).
- **Milestone 3 (testable):** host runs a tiny TCP echo server; guest kernel connects via a *kernel-assisted* minimal path, or simply verify TCP frames appear/are received via capture before any TCP state machine exists.

Defer to Phase 3: real ARP/IP/ICMP/UDP stack in userspace.

## Phase 3 — Minimal userspace bring-up (testable before the stack exists)

- Enable MMU if not already on: identity-map kernel + DMA regions; separate user page tables later.
- ELF64 loader for a userspace hello world; one trap vector (`SVC`/`HVC`), a `sys_send`/`sys_recv` ABI:
  - `send(bytes)` — copies user buffer to NIC, DMA, TX.
  - `recv(bytes)` — copies last received frame out to user.
  - (Later: `recv` with flags for "block until packet".)
- Non-blocking semantics first; a sleep/wake mechanism comes with TCP.
- **Milestone 4 (testable):** userspace binary runs under the kernel, makes a raw syscall, transmits a packet, guest receives the host's reply. This is the moment the userspace boundary is real — keep it as early as possible.

## Phase 4 — Stack in userspace (ARP, IPv4, ICMP, UDP) — testable target: ping

- Static IP assignment from a kernel argument (no DHCP).
- ARP: send request, receive reply, small table with expiry.
- IPv4: header build/parse, **software checksums** (correct and easy to verify), loss-free traffic (static routes not needed on tap/user-net).
- ICMP echo and **TCP** deferred to next phase.
- **Milestone 5 (testable):** userspace `ping` replies from a host-side tool, and/or QEMU's user-mode NAT IP stack answers the guest's ICMP request. Expected to work with `user` networking + a static guest IP; tap+tcpdump works the same way if you have tun perms.

## Phase 5 — TCP in userspace — testable target: host echo server

- Fixed-window, single-connection, per-socket state machine. Necessary minimum: SYN/SYN-ACK/ACK, data send/recv, RTO timer with simple backoff, retransmit on RTO, software checksums, basic duplicate/reorder tolerance. **No congestion control, no delayed ACKs, no SACK** — list these as known gaps.
- Timers: a simple periodic timer IRQ or a `poll`-driven timeout; since the stack is userspace, timer wakeups must be wired through the syscall ABI (e.g., `sys_sleep`).
- **Milestone 6 (testable):** userspace TCP client connects to a host TCP echo server (`hostfwd` over `user` networking, or directly over `tap`), sends a message, and prints the echo back on the serial/logging console.

## Phase 6 — Hardening and cleanup

- Buffer lifecycle (no frees while DMA pending; no leaks across refill), ring watermark behavior, RX/TX concurrency.
- Protocol hardening: ICMP/UDP malformed-packet handling, TCP state cleanup on RST/tear-down, ARP expiry.
- Interrupts instead of polling (virtio-mmio MSI-X / GIC) only after polling is solid.
- Optional: second TCP connection, a simple socket-table.

## Test strategy (repeatable from day 1)

1. **Serial markers** per milestone (`virtio-ok`, `ping-ok`, `tcp-ok`) — each test is a grep, runnable in CI via `tools/run.sh`.
2. **Packet capture** via `-netdev dump,file=...` at kernel-only milestones; `tap`+`tcpdump` later.
3. **Host-side servers** for the final milestones: a Python one-liner TCP echo server or `nc`.
4. **A host-side mock**: implement the userspace stack behind an interface (`nic_send`/`nic_recv`) that has a QEMU/virtio backend *and* a host socket backend. The host mock lets the full stack be unit-tested and tuned without booting QEMU — this is the single best tool for actually finishing a TCP stack. (Best value: you can iterate on TCP logic at host speed.)

## Hard parts, in order of expected pain

1. **Virtqueue/ring correctness** (descriptor ownership, barriers, used-ring wrap, DMA buffer lifetime). Everything else is downstream of this — if the rings are right, everything else is mostly protocol tables and data structures. Debugging visibility (`dump.pcap`, guest logging) is limited here; get serial + pcap working early.
2. **DMA/buffer management.** Contiguous frames, refill loops without leaks, no frees during in-flight DMA, identity mapping vs MMU.
3. **Checksum strategy.** Negotiating offloads (`CSUM`, `GUEST_CSUM`) is where subtle bugs live. Stay software-checksummed (`CSUM` off by default) and verify captures with tcpdump.
4. **TCP state machine** — retransmission timers, sequence arithmetic, windows, duplicates. The most days-of-the-project; the host-mock makes it tractable. Do not attempt multitasking/concurrency here.
5. **Userspace boundary.** ABI design (blocking vs nonblocking, copying, buffer limits, what happens on a crashing userspace stack) and the loader. Keep it boring: `send`/`recv` of fixed-size buffers first.
6. **Timing/timekeeping.** No laptop clock; a simple monotonic timer/IRQ needed before retransmission can be tested honestly.
7. **Debugging tooling/visibility.** Boot logs, pcap, QEMU `-monitor` for device state. Build this once, early, and it pays for itself.

## Explicit non-goals and known gaps

IPv6, DHCP, DNS, fragmentation, congestion control/SACK/delayed-ACKs, real time-of-day, multicast, performance tuning, security hardening of the stack. TCP will be "correct enough to survive a host echo server," not RFC-compliant.

## Suggested commit/milestone order

1. Skeleton + console + QEMU harness → **M0**
2. Virtio discovery + queues, no traffic → **M1**
3. TX only (fixed frame) → **M2**
4. RX only → **M3** (polling)
5. Userspace loader + raw syscall ABI → **M4**
6. Userspace ARP/IPv4/ICMP → **M5 (ping-ok)**
7. Userspace TCP → **M6 (tcp-ok)**
8. Hardening + interrupts → **M7**

Each step ends with an observable marker and is independently shippable; you can stop anywhere and still have something demonstrable.

### Answer H

This plan prioritizes getting a "heartbeat" (Ping) working as quickly as possible. In a hobby OS, the biggest trap is trying to implement a full Berkeley Sockets API before you can even move a single bit across the wire.

### The Roadmap

#### Phase 1: The Hardware Interface (Virtio-net Driver)
**Goal:** Move raw bytes between your memory and the QEMU device.
*   **Implement Virtqueue mechanism:** Manage the Descriptor Table, Available Ring, and Used Ring.
*   **Implement Virtio-net specific ring handling:** Handle the `TX` and `RX` descriptor chains.
*   **Polling vs. Interrupts:** Start with **polling** the `Used Ring` to avoid the complexity of interrupt handling/IDT setup early on.
*   **Testable Milestone:** A "Packet Logger." If you can receive a frame and print its hex dump to the serial console, you have cleared the first hurdle.

#### Phase 2: The "Ping" Milestone (L2/L3/ICMP)
**Goal:** Establish communication via ICMP. This proves your stack can parse headers and respond to requests.
*   **Ethernet Driver:** Implement Ethernet frame parsing (MAC addresses, EtherType).
*   **ARP (Address Resolution Protocol):** You cannot send IP packets without knowing the gateway's MAC address. Implement a simple ARP cache.
*   **IPv4 Parser:** Minimal parsing of the IP header (checksum validation is critical here).
*   **ICMP Implementation:** Implement the "Echo Request" and "Echo Reply" logic.
*   **Testable Milestone:** `ping <gateway_ip>` works from the host/guest.

#### Phase 3: The "Stateless" Data Milestone (UDP)
**Goal:** Move actual payload data without managing connection states.
*   **UDP Header Parsing:** Handle ports and checksums.
*   **Buffer Management:** Implement a simple packet buffer (often called `mbufs` or `sk_buffs`) to pass data from the driver up to the transport layer.
*   **Testable Milestone:** A simple UDP "Echo" server. Send a packet from the host via `nc -u` and see it arrive in your OS.

#### Phase 4: The "Reliability" Milestone (TCP)
**Goal:** Implement a stateful connection. This is the most complex part of the stack.
*   **TCP State Machine:** Implement `LISTEN`, `SYN-SENT`, `ESTABLISHED`, `FIN-WAIT`, etc.
*   **Sequence & Acknowledgement Numbers:** Handling the math of windowing and byte tracking.
*   **Retransmission Timer:** A mechanism to resend packets if an ACK isn't received.
*   **Testable Milestone:** A basic TCP client that can successfully complete a 3-way handshake.

#### Phase 5: The "Userspace" Milestone (Socket API)
**Goal:** Abstract the stack so applications can use it.
*   **Socket Abstraction:** Create a file descriptor-like interface (`socket()`, `bind()`, `connect()`, `send()`, `recv()`).
*   **System Call Interface:** If your OS has a syscall layer, map these functions to the kernel-side stack.
*   **Testable Milestone:** A "Hello World" program that fetches a string from a local TCP server.

---

### The "Hard Parts" (The Reality Check)

1.  **The Virtio Memory Barrier:** Virtio relies heavily on memory ordering. If you don't use proper memory barriers (or `volatile` correctly in a way that prevents compiler optimization), the device will see corrupted descriptors, leading to silent failures or QEMU hangs.
2.  **TCP Congestion & Flow Control:** Implementing a "working" TCP is easy; implementing one that doesn't collapse under high latency or packet loss is very hard. Start with a "Stop-and-Wait" or very naive sliding window.
3.  **Memory Fragmentation/Management:** Networking involves high-frequency allocation and deallocation of small buffers. If your allocator isn't efficient or suffers from fragmentation, the network stack will eventually "leak" all your system memory.
4.  **The Checksum Trap:** IPv4, TCP, and UDP all use checksums. If your checksum implementation is slightly off (e.g., incorrect handling of the 1's complement sum), packets will be silently dropped by the host or the router, making debugging a nightmare.
5.  **Concurrency/Race Conditions:** As soon as you move from polling to interrupts, you have a race: an interrupt arrives while the CPU is mid-way through processing a previous packet. You will need robust locking or a lock-free ring buffer.

### Answer I

# Minimal userspace-capable TCP/IP stack on virtio-net (QEMU) — plan

**Scope.** Goal: a hobby OS that boots in QEMU, talks to the host over virtio-net, and can run an end-to-end TCP client/server from *userspace*. The stack runs in ring 3; the kernel only owns the device driver, memory, and a tiny syscall ABI. Everything below assumes x86_64 + QEMU user-mode networking (slirp) as the host connection.

**Key decisions (make these first):**

- **Stack placement:** ARP/IPv4/TCP live in userspace; kernel exposes `net_send` / `net_recv` syscalls only. Rationale: this is the thing you want to validate, and kernel stays small.
- **Virtio variant:** split virtqueues (simpler than packed), `virtio-net-pci` device, modern virtio-pci transport if the legacy path proves painful (both are supported by QEMU; legacy is easier to debug, modern is better documented — decide at Phase 1). Accept only `VIRTIO_NET_F_MAC`; do *not* rely on RX checksum offload or MRG_RXBUF.
- **Packet I/O style:** polling, no interrupts in v1. Interrupts (legacy INTx or MSI-X) are a later hardening item.
- **Networking config:** static IPv4 (e.g. 10.0.2.15/24, gateway 10.0.2.2). DHCP/DNS are Phase-5 polish, not MVP. slirp does provide a default network; verify the exact gateway/DHCP behavior on your QEMU build rather than trusting a doc.
- **Testing target:** QEMU with `-display none -nographic -serial stdio`, so all gates are observable via serial output and exit codes.

---

## Phase 0 — Boot skeleton (testable: "hello from kernel")

- Multiboot2 (or a tiny 1 MiB ELF loader) → kernel at 1 MiB, bare x86_64.
- IDT with minimal handlers; 16550 serial driver; UART write.
- Physical bump allocator (1–4 GiB, DMA-friendly region).
- Memory map from multiboot2/boot info; log it.

**Gate 0:** QEMU boots and prints a banner via serial. No dependencies — proves the toolchain, bootloader, and QEMU flags. *Build the boring plumbing here, not later.*

## Phase 1 — PCI scan + virtio-net attach (testable: "device found")

- Walk PCI config space (vendors 0x1af4 = virtio), match PCI device IDs for virtio-net (legacy: 0x1001; modern virtio-net: 0x1041 — confirm against the virtio spec).
- Negotiate version, accept features (`F_MAC`), initialize queue setup, expose the MAC.
- Keep a `drivers/virtio/net` module; everything else is no-op.

**Gate 1:** Kernel logs device id, negotiated features, and MAC address. Fail loudly on unsupported device — this is the first real wall.

## Phase 2 — Virtqueue setup + TX/RX (testable: "host sees our packets")

- Allocate rings (RX queue 0, TX queue 1) and buffers in the DMA region; identity-map or use a simple kernel-owned DMA region (the driver, not userspace, owns these).
- **TX path:** build virtio-net header + payload, queue descriptor, doorbell, poll used ring, recycle buffer.
- **RX path:** keep RX queue filled; on completion, detach the buffer, hand the packet off to the kernel path, re-add buffer.
- Write a `virtio_net_send/recv` kernel-internal API.

**Gate 2:** Host observes guest traffic — pcap dump of the user netdev (`-netdev user,id=...,pcap=guest.pcap` on recent QEMU) or a tap+tcpdump, plus guest-side "sent N bytes / received N bytes" counters. This is the first genuinely *end-to-end* signal: QEMU passes packets both ways.

## Phase 3 — ARP/IPv4/ICMP in userspace (testable: "ping works")

- Syscall ABI (System V, int 0x80 or SYSCALL/SYSRET — pick one and freeze it):
  - `net_send(buf, len)` → bytes sent
  - `net_recv(buf, len)` → bytes received
  - small `exit`/`yield` so userspace test binaries terminate cleanly
- Userspace: ARP cache + responder/requester, IPv4 sender/receiver, ICMP echo request/reply. No TCP yet — this proves the kernel↔userspace path *and* the network stack against a real host.
- Static ARP for the gateway; no routing table.

**Gate 3:** A userspace `ping 10.0.2.2` prints a reply, or (if slirp doesn't answer ICMP echo) the host-side pcap shows the ARP/ICMP exchange and the guest logs one successful inbound echo reply. Fallback test, in descending order of preference: (a) end-to-end ping, (b) ARP reply + echo observed on the wire, (c) guest sends and host pcap confirms TX.

## Phase 4 — TCP (testable: "HTTP GET from guest")

- Userspace TCP: connection table, SYN/ACK handshake, reliable stream with a retransmit timer, receive reassembly (limited in-order buffering; out-of-order readable as a known gap), window advertisement, RST/timeout handling.
- Timer: kernel periodic interrupt (PIT channel 0) with a `get_ticks` syscall so userspace TCP can schedule retransmits — *do not* put TCP timers in the kernel.
- Wire it to the Phase 3 loopback-style `net_recv`/`net_send` path, not directly to virtio.

**Gate 4:** Host runs a server (`python3 -m http.server` / `nc -l`); guest TCP client connects to 10.0.2.2, sends `GET /`, receives a valid HTTP response with status 200 and expected body. That's the headline result of the project. Plus: a self-test that does an in-guest echo via a loopback-ish second TCP connection to prove retransmit logic under loss.

## Phase 5 — Polish (explicitly optional, in this order)

1. Static-IP is a crutch — add a DHCP *client* against 10.0.2.2 / verify slirp behavior; consider DNS.
2. Interrupts (legacy INTx or MSI-X) to replace polling; tune queue sizes, buffer counts, and TX/RX coalescing.
3. Zero-copy ABI: shared packet ring between kernel and userspace; keep it optional.
4. UDP (DHCP, DNS, ICMP echo already covered), then IPv6, then alternatives like virtio-net offloads — explicitly **not** on the MVP path.

**Hard-cut gate:** if Phase 4 fails on something like virtio or userspace boundary, stop and fix the foundation; don't pile TCP on a flaky base.

---

## Hard parts (name these honestly up front)

1. **Kernel↔userspace boundary.** Page tables, ring 3, a syscall gate, early-boot memory layout. This is the single biggest architectural investment — decisions made here shape everything else.
2. **Virtqueue correctness.** Descriptor layout, little-endianness, doorbells, feature negotiation, RX buffer recycling. One wrong byte and packets silently disappear. Get this right in Phase 2 and *before* any TCP code is written.
3. **TCP retransmit/state machine.** The largest single engineering sink and the least testable until the end. Mitigate by scope: no congestion control, no zero-window handling, limited reassembly, minimal options — and a self-test with a controlled loss injector.
4. **ABI safety.** Never let userspace write DMA descriptors or rings; all packet copies happen in kernel; user buffers are bounded. A userspace ABI bug is a security bug, not a crash.
5. **Interrupts/timers.** Keep v1 fully polled (no MSI, no APIC) to avoid the debugging rabbit hole; revisit only after Phase 4 is green.
6. **QEMU/slirp quirks.** Verify, don't assume: gateway reachability, static vs DHCP config, whether slirp answers ICMP echo, whether `pcap=` is available on your QEMU build. Pin the versions in your README.

## Testing strategy

- One harness target: `qemu -display none -nographic -serial stdio -m 128M ... -netdev user,id=net0,hostfwd=...,pcap=dump.pcap -device virtio-net-pci,netdev=net0,mac=52:54:00:11:22:33` (flags to be verified on your version).
- Kernel prints `GATE: <phase> ok` lines; userspace test binary prints `PASS`. Makefile grep + host-side pcap validation.
- Each phase is a separate qemu bootable image + gate test; do not fuse later phases into earlier boots.

## Explicit non-goals (scope discipline)

IPv6, real routing/multi-NIC, full TCP congestion control, TCP offload/checksum-by-device, zero-copy on the MVP path, multiboot advanced features beyond what Phase 0 needs, and anything resembling a Linux-compatible socket ABI.

---

Tell me which display/test mechanism you want (serial + pcap vs tap + tcpdump), your intended static IP/gateway, and whether you prefer polling or interrupts for v1, and I can turn this into a concrete phase-by-phase task list with per-file commit order and gate commands. One note: I couldn't execute QEMU or the toolchain from here (no shell in this environment), so all QEMU flags and device IDs above are illustrative and need on-the-machine verification.

### Answer J

Empty directory, so this is a green-field design question. Here's a concrete plan.

# Minimal TCP/IP stack over virtio-net (QEMU)

## Guiding decisions
- **Target a *userland* stack first.** Design the stack to run in user space with a thin "device service" in the kernel. You iterate fast, can `ptrace`/core-dump, and test without kernel networking. Make the code compile for both spaces by abstracting I/O behind one interface.
- **Use virtio-mmio, not virtio-pci** (if ARM) or minimal virtio-PCI (if x86). MMIO needs no bus enumeration — just map registers, allocate a virtqueue, go.
- **One buffer abstraction (mbuf/cluster)** from day one; retrofitting it later is painful.

## Work ordered for early testability

**Phase 0 — virtio driver + raw frames (day-one testable).**
Map MMIO, reset device, negotiate features, set up RX/TX/event virtqueues. Send a hand-crafted Ethernet frame, receive one back.
> *Testable today:* put QEMU on `-netdev tap,...` and `tcpdump -i tap0` on the host. You'll literally see your frame.

**Phase 1 — ARP + ICMP echo = working ping.**
This is the first true end-to-end milestone: ping exercises Ethernet → ARP → IP → ICMP → virtio all at once.
> *Testable:* ping from the guest to the host/gateway.

**Phase 2 — IPv4 core.**
Header parse/build, default-route to gateway, checksum (RFC 1071). Fragmentation can wait.
> *Testable:* `ping` still works; add `traceroute`-style TTL checks.

**Phase 3 — UDP.**
Minimal socket semantics. Great debugging surface.
> *Testable:* host `nc -u` against your stack.

**Phase 4 — TCP.**
See "hard parts." Build incrementally: SYN/SYN-ACK handshake → data transfer → FIN → then reliability.

## The hard parts (name them up front)
1. **Virtqueue memory layout** — descriptor chains, `avail`/`used` ring indexing with wraparound, cache-line alignment, and memory barriers. This is where most hobby implementations silently fail.
2. **Interrupt handling** — virtio-mmio interrupt line vs. polling. Start with **polling** for determinism, add interrupts once polling works.
3. **Buffer management** — mbuf refcounting, zero-copy, and correct `used`-ring notification. Bugs here look like random memory corruption.
4. **TCP sequence-number arithmetic** — wraparound-safe comparisons, and the whole reliability loop: RTO estimation (RFC 6298), retransmit timer, duplicate-ACK handling, out-of-order queueing.
5. **Timers** — a timer wheel precise enough for retransmits and delayed ACKs, decoupled from the main loop.
6. **ARP cache** — aging, incomplete-queue, resolving multiple next-hops.
7. **Userspace-capability boundary** — if kernel-resident, the IPC/privilege split for the device service; if userland, keep the frame I/O behind one port.

## Testing strategy (do this early)
- Use **`-netdev tap`** so host `tcpdump`/`ping`/`nc` observe guest traffic directly — this is your oracle.
- Add a **loopback/pseudo-device** later for deterministic unit tests of the state machines (especially TCP) without timing dependence.
- Run the stack under a host-side harness that can inject crafted frames to test edge cases (reordering, dup ACKs, checksums).

## Suggested module sketch
```
/net
  virtio/      (mmio regs, virtqueue, rx/tx rings)
  frame/       (eth build/parse)
  arp/
  ip/
  icmp/
  udp/
  tcp/         (state machine, seg queue, rto)
  socket/      (userland API: connect/send/recv)
  buf/         (mbuf/cluster)
  timer/
```

**Bottom line:** get virtio sending raw frames visible on a host tap interface in phase 0 — that single win lets you test every layer above it, and the hard parts (virtqueue layout and TCP reliability) are isolated and named before you commit to them.

### Answer K

No file-writing tool is available, so the deliverable is the plan itself. Here it is.

---

# A Minimal Userspace-Capable TCP/IP Stack for a Hobby OS (virtio-net + QEMU)

## Guiding principles

1. **Userspace driver, kernel only for traps + context switch.** The whole point of "userspace-capable" is that the NIC driver, the packet buffer pool, and the stack live in a user process. The microkernel provides only: exception/trap dispatch, `fork`, `exec`, `mmap`, message passing (or shared pages), and a minimal syscall to map the virtio device's shared memory into a user address space.
2. **Testable after every layer.** Each layer gets its own exit criterion that can be checked *without* the layers above it, via a loopback-style harness or by dumping bytes.
3. **Byte-oriented correctness over feature completeness.** Prioritize a single, well-understood path (IPv4 + TCP over Ethernet/virtio, DHCP for bring-up) over a large one.

## The stack layout (top → bottom)

```
[ user apps: shell, tftp/nc, http ]   <- a couple of socket-like syscalls
        |  BSD-ish socket API shim
   -------------------------------
   |  TCP  |  UDP  |  ICMP (echo) |  <- reassembly, checksums, timers
   -------------------------------
   |  IP (v4, + fragments)         |  <- routing table (1 iface), ARP
   -------------------------------
   |  L2: Ethernet headers         |
   -------------------------------
   |  VIRTIO-NET (user driver)     |  <- ring buffers, descriptor chaining
   -------------------------------
   virtio device  <--  QEMU -device virtio-net-pci (or -netdev user/bridge)
```

---

## Ordered work — with an early test after each step

### Phase 0 — Harness + "hello over the wire" (testable in ~1 day)
- Boot the OS in QEMU with `-device virtio-net-pci`.
- Write the **virtio-net driver skeleton**: map the device's config + the PCIe MMIO bars, reset the device, read `status`, and configure the network interface by hand with a fixed IP/MAC.
- **Early test:** a **loopback-free "can I even talk to the device?"** check — read the device's MAC from config, then use the driver's *receive* path to capture the very first packet the emulated NIC sees (e.g. from QEMU's `-netdev user`, which starts with a DHCP/ARP preamble). Print the raw bytes with `xxd`. If you can capture and hexdump real packets, the driver's memory mapping, ring setup, and interrupt/notification plumbing are essentially proven.

> This is your earliest meaningful milestone: **no protocol logic yet, just a working rx/tx ring + interrupt or polling path.**

### Phase 1 — Raw Ethernet I/O, no protocols (testable)
- Fill in **tx**: push a crafted Ethernet frame through and confirm it leaves the NIC. Confirm with QEMU's `-netdev user,netdev=n0` + `hostfwd` or by running `tcpdump`/`socat` on the host against the user-mode network stack.
- **Early test:** transmit an Ethernet frame from your OS; confirm `tcpdump` on the host sees it. Symmetrically, confirm host→guest delivery in the receive path. You now have a **bidirectional raw byte pipe.**

### Phase 2 — L2 essentials: ARP + ICMP
- **ARP:** answer ARP requests for your IP and probe peers.
- **ICMP echo:** implement `icmp_checksum` and reply to ping.
- **Early test:** `ping` your guest from the host (QEMU user-mode net lets the host reach a guest IP). Passing ping proves your checksums, Ethernet framing, and rx/tx ordering all work end-to-end at L2/L3. This is the classic first "it really works" gate.

### Phase 3 — IPv4 send/receive + fragmentation
- Build the IPv4 header, simple one-route routing table (default route → gateway), basic IP receive path with header validation and fragmentation reassembly.
- **Early test:** send/receive arbitrary IPv4 payloads between two guests (two QEMU VMs on a shared `-netdev bridge`) or guest↔host. 

### Phase 4 — UDP + a tiny application
- UDP checksum + demultiplexing by port.
- **Early test:** a **TFTP or DNS-over-UDP client/server.** TFTP is the traditional and smallest useful UDP app; a working `tftp` file transfer from the guest proves the whole L2→L4 path and gives you something visibly useful.

### Phase 5 — TCP (the big one)
- Implement the state machine (RFC 793/1122): `SYN/SYN-ACK/ACK`, sequence/ack handling, selective ack, retransmission timer, sliding window, `FIN/RST`, Nagle/ delayed-ACK coalescing basics.
- A **stream socket API** exposing `socket/connect/read/write/close` (a minimal subset of BSD sockets) so apps see a byte stream.
- **Early test:** an **HTTP GET** (curl on the host → tiny in-guest or host-backed web server, or guest→host). A successful `GET /` returning HTML is the milestone that proves TCP reliability, flow control, and retransmit all work.

### Phase 6 — Polish
- DHCP (bootstrap address config), IPv6 basic, TCP window scaling / SACK, socket `select`/poll, a demo `httpd`/`shell` over the network.

---

## The hard parts — named explicitly

- **The virtio-net driver itself.** Descriptor ring semantics, head/tail/index bookkeeping, descriptor chaining, notification vs. interrupt mode, and device status transitions are the *first* real wall. Get the index math wrong and you get silent corruption or lost packets. *(Phase 0)*
- **TCP state management and the retransmission timer.** This is the single hardest subsystem: correct handling of the connection state machine, sequence-number wraparound, the retransmission/keepalive timers with accurate timeouts, and backpressure flow control. This is where most hobby stacks fail or hang. *(Phase 5)*
- **Memory management for packets.** Deciding between **copy-in/copy-out** (simple, safe, slow) vs. a shared **zero-copy buffer pool** with reference counting. Even the simple copy path must handle **scatter/gather** (many small RX buffers → one TCP segment, and vice-versa for TX). *(Phases 0–5)*
- **Checksums and byte order.** Offload-friendly but you must compute IPv4/UDP/TCP checksums correctly (16-bit one's complement, one's-complement addition across boundaries) and handle host↔network byte order everywhere. *(Phases 2–4)*
- **Fragmentation & reassembly.** Correct, timer-bounded reassembly with proper buffer bookkeeping; easy to leak or overflow. *(Phase 3)*
- **Concurrency & sockets.** If your apps are multi-threaded, the socket/table structures need locking or per-socket isolation, and TCP timers must not race with the main loop. *(Phase 5)*
- **Debuggability under no debugger.** Much of this has to be validated by **captured-byte inspection and host-side `tcpdump`**, so building a good packet-dump/logging channel early is essential. *(Phases 0–5)*

---

## Suggested repo layout

```
src/
  kernel/          # traps, mm, syscall surface for mmap+device mapping
  net/
    virtio/        # virtio-net driver + ring
    eth/           # Ethernet framing
    arp.c icmp.c ip.c udp.c tcp.c
    socket_api.c   # BSD-ish surface for user apps
  apps/            # tftp, http client, shell
```

**Milestones recap (each independently testable):** (0) capture first packet from the device → (1) host `tcpdump` sees your tx / your rx sees host → (2) `ping` works → (3) guest↔guest IPv4 → (4) TFTP over UDP → (5) HTTP GET over TCP → (6) DHCP/IPv6/polish.

### Answer L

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
