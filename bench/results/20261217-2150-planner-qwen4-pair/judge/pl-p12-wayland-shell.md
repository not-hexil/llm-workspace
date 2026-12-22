# Task pl-p12-wayland-shell

## Prompt

Plan the architecture of a Rust Wayland desktop shell (status bar, launcher, notification daemon) for a
wlroots-based compositor. Cover process structure, protocols, rendering, IPC between components, and the
order to build it in.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Uses layer-shell (zwlr_layer_shell_v1) for bar/launcher/notifications surfaces; notes protocol availability
2. Notification daemon implements org.freedesktop.Notifications over D-Bus
3. Process structure decision (single daemon vs separate processes) with failure isolation reasoning
4. Rendering approach (CPU with tiny-skia/softbuffer vs GPU with wgpu) and HiDPI/fractional scaling
5. IPC between components with versioning and back-pressure; survives compositor restart
6. Build order with an early end-to-end milestone (a bar showing a clock) and tests where possible

## Answers

### Answer A

# Architecture Plan: Rust Wayland Desktop Shell (wlroots-based)

## 1. Goals & Scope

A desktop shell provides the "chrome" a compositor alone doesn't: a **status bar**, an **application launcher**, and a **notification daemon**. It sits alongside (or on top of) a wlroots compositor like Sway/Hyprland and talks to it exclusively via Wayland protocols.

**Non-goals for v1:** tiling logic, window decoration, session management (logind), color management.

---

## 2. Process Structure

Two viable topologies; pick **B** for v1 and migrate to A only if needed.

### Option A — Single monolithic binary
One process owns the Wayland event loop, renders the bar/launcher, and hosts the notification daemon.

- ✅ One `wayland-client` event loop, one render loop, trivial synchronization.
- ❌ A crash in the notification daemon kills the bar; harder to restart a component; notification clients can't keep working while you're iterating on the bar.

### Option B — Shell daemon + thin client processes (recommended)

```
┌─────────────────────────────────────────────────────────┐
│ wayland compositor (wlroots, e.g. your own or Sway)     │
└────────────┬───────────────┬──────────────┬─────────────┘
             │ wayland       │ wayland      │ wayland
      ┌──────▼──────┐ ┌──────▼──────┐ ┌─────▼──────────┐
      │ shell-bar   │ │ shell-launch│ │ shell-notifd   │
      │ (layer-surf)│ │(xdg-popup)  │ │ (notif daemon) │
      └──────┬──────┘ └──────┬──────┘ └────────┬───────┘
             └───────────────┴─────────────────┘
                    Unix socket IPC
             (shell-ipc daemon / message bus)
```

- **`shell-bar`** — connects to the compositor as a normal client, creates a `zwlr_layer_shell_v1` layer surface (top/bottom, exclusive zone), renders clock/workspaces/battery/tray. Owns a wgpu or tiny-skia/pango software or GPU renderer.
- **`shell-launcher`** — a Wayland client that maps an `xdg_popup` (or `zwlr_layer_shell_v1` overlay) when triggered by a hotkey forwarded through IPC from the bar/compositor; lists apps from `.desktop` files, runs them via `spawn`.
- **`shell-notifd`** — implements `org_kde_kwin_notification` or, better, the emerging **`org.freedesktop.Notifications` over D-Bus + `ext-notification`-style server** — in practice for Wayland there is no stable upstream notification protocol yet, so the pragmatic route is: implement the **KDE notification protocol** *or* act as the **D-Bus `org.freedesktop.Notifications` daemon** and display via a layer surface.
- **`shell-ipc`** (optional, can be folded into `shell-bar`) — a small Unix-socket daemon exposing `subscribe`/`publish` topics (see §5), so any component or user script can push updates ("volume changed", "battery low").

Each process is an independent binary sharing a **common library crate** (`shell-core`: config, IPC client, winit-free event loop helpers). One cargo workspace:

```
workspace/
├── Cargo.toml
├── crates/
│   ├── shell-core/      # config, IPC types, theming, text layout
│   ├── shell-bar/
│   ├── shell-launcher/
│   ├── shell-notifd/
│   └── shell-protocol/  # generated wayland client code for protocols we use
└── proto/               # .xml files: layer-shell, kde-kwin-notification, xdg-popup...
```

**Lifecycle:** a tiny supervisor (systemd user units or a ~200-line `shell-launch` binary) starts the daemon trio, sets `WAYLAND_DISPLAY`, and respawns on crash. The compositor's config binds hotkeys to `shell-launcher` and to DBus/socket commands for the bar.

---

## 3. Protocols

### Required
| Protocol | Use | Who implements |
|---|---|---|
| `wl_compositor`, `wl_shm`, `wl_seat`, `wl_output` | basic client plumbing | all clients |
| `xdg-decoration` | undecorated popup surfaces | launcher, bar |
| `xdg_popup` | launcher window anchored to seat cursor | launcher |
| `zwlr_layer_shell_v1` | status bar + popup overlays anchored to screen edges, exclusive zones | bar, notifd, launcher |
| `wl_data_device` | (optional) drag from notifications | notifd |

### Strongly recommended
| Protocol | Use |
|---|---|
| `fractional-scale-v1` | HiDPI bar text |
| `viewporter` | crisp scaling of layer surfaces on fractional DPI |
| `pointer-constraints` / `relative-pointer` | launcher mouse capture |
| `output-management-v1` or `wlr-output-management` | bar placement on multi-monitor |
| `input-inhibit` | launcher inhibiting input while open (optional) |
| `xdg-output` | monitor topology for per-monitor bars |

### Notifications
Upstream Wayland has **no** stable notification protocol. Options in order of pragmatism:
1. **D-Bus `org.freedesktop.Notifications`** — every libnotify app already speaks it; `shell-notifd` registers on the session bus, renders popups via layer-shell. ✅ Recommended.
2. `ext-notification-shell-unstable-v1` / KDE `org_kde_kwin_notification` — only if you also control the compositor and want native Wayland clients.

Use `wayland-client` + `wayland-protocols` + `wayland-scanner` (build.rs) to generate the protocol bindings; avoid wrapping libwayland entirely.

### Keyboard/shortcut plumbing
The launcher must be summoned by a hotkey. Cleanest path: compositor binds a hotkey → runs `shell-launch`/socket command (`shell-ipc toggle-launcher`). Avoid the bar trying to grab global hotkeys as a plain client (not possible on Wayland).

---

## 4. Rendering

Two tiers; design so the renderer is a trait and start with the simple one.

### Tier 1 (v1): software rendering with `tiny-skia` + `swash` + `fontdb`
- Bar and notifd render into a shared `wl_shm` buffer (double/triple-buffered with an `Arc<Buffer>` swap or `wl_buffer` release callback).
- Text: shape with `swash`/`fontdb`, rasterize to the shm buffer. Pango is an alternative but pulls in heavy deps and GLib.
- Launcher gets the same renderer.
- Fast to build, zero GPU dependency, fine at 1080p–4K for chrome elements.

### Tier 2 (optional): `wgpu` + EGL/GL ES2 via `wl_egl` or `wayland-egl`
- Only if you later want animations, blur, or heavy vector art.
- Keep behind `renderer::Renderer` trait: `present(&self, frame: &Frame)`.

**Frame pacing:** each renderer process runs its own `EventLoop` with a `WlEventLoop` wrapper (e.g. `smithay-client-toolkit` or a hand-rolled `wayland-client` loop with `poll` + timeout). Redraw on: damage from compositor (`buffer.damage`), IPC messages, timers (clock tick). Don't spin the CPU — use frame callbacks + fd polling.

**Text layout caching:** cache shaped glyph runs keyed by (text, font, size) in the bar since clock/workspaces re-render constantly.

**Compositor assumption:** layer surfaces with exclusive zones resize the bar's available area — handle `configure` events and re-layout, never assume a fixed size.

---

## 5. IPC Design

Minimal, dependency-light, and composable:

**Transport:** Unix domain socket at `$XDG_RUNTIME_DIR/shell/ipc.sock` (or per-component sockets).

**Message format:** length-prefixed JSON lines (or `bincode` if you want speed — v1 doesn't need it). Keep schemas tiny and versioned:

```rust
enum IpcMessage {
    // client → daemon
    Subscribe { topics: Vec<String> },
    Publish   { topic: String, payload: Value },
    Command   { name: String, args: Value },   // e.g. "toggle-launcher"
    // daemon → client
    Event     { topic: String, payload: Value },
    Ack       { id: u64 },
}
```

**Topics (pub/sub):**
- `bar.update` — payload fragments (workspaces, volume, battery) so the bar can render modularly.
- `notif.push` / `notif.dismiss` — external tools (`notify-send` via D-Bus is separate; this is for internal wiring).
- `launcher.toggle`.

**Why not D-Bus for everything?** D-Bus is the right choice for notifications (client compatibility) but wrong for high-frequency internal events (serialization overhead, bus daemon dependency). Hybrid: **D-Bus for notifications, Unix socket for shell-internal IPC.**

**Shared Rust types:** define `IpcMessage` in `shell-protocol`, use `serde`, and generate nothing — both ends are Rust. For external scripts, provide a `shell-cli` thin binary (`shell-cli publish battery 87`) so zsh scripts can drive the shell without linking anything.

---

## 6. Configuration & Theming

- Config: TOML (`~/.config/shell/config.toml`) — fonts, colors, bar modules, launcher sources, notification timeouts.
- Hot-reload: `shell-ipc` watches the file (`notify` crate) and publishes `config.reload`; components re-read lazily.
- Theme: named color schemes (catppuccin-style) in TOML; `shell-core::theme` resolves them into the renderer.

---

## 7. Build Order (incremental, each step testable)

**Phase 0 — Scaffolding (1–2 days)**
Cargo workspace, CI, `shell-protocol` with layer-shell XML + generated bindings, `EventLoop` helper wrapping `wayland-client` with fd polling and frame callbacks. Test with `WAYLAND_DEBUG=1` against a reference compositor (Sway or a minimal wlroots demo).

**Phase 1 — Status bar (1–2 weeks)** ← first visible win
1. Connect, create `zwlr_layer_shell_v1` surface, commit a solid color, verify it appears anchored top with exclusive zone.
2. `wl_shm` rendering loop: draw static text with `tiny-skia`.
3. Handle `configure` (size/scale changes), damage-driven redraw, frame callbacks.
4. Modules: clock (`time` crate), workspaces (listen via compositor-specific protocol later; v1 can read from `shell-ipc`), battery (`upower` D-Bus or `/sys/class/power_supply`).
5. Click handling: `wl_pointer`/`wl_touch` on the layer surface → IPC commands.

**Phase 2 — IPC bus + CLI (few days, do before launcher)**
Unix socket daemon (fold into bar or standalone), pub/sub, `shell-cli`. Wire clock → `bar.update` → bar redraw as the dogfood path.

**Phase 3 — Notification daemon (1 week)**
1. Register as `org.freedesktop.Notifications` on the session bus (`zbus` crate), implement `Notify/CloseNotification/GetServerInformation`.
2. Render popups as bottom-right layer surfaces with timeout/animation-less dismiss.
3. Verify with `notify-send` from any libnotify app.

**Phase 4 — Launcher (1 week)**
1. Scan `~/.local/share/applications` + `/usr/share/applications` for `.desktop` files (crate: `desktop-entry` or hand-roll; parse `Exec`, `Icon`, `Categories`).
2. Map an `xdg_popup` on trigger (IPC `launcher.toggle`), render a searchable list (keyboard nav via `wl_seat` key events), `Exec` via `shell` spawn with `$WAYLAND_DISPLAY` inherited.
3. Fuzzy filter (`nucleo-matcher`), icons via `icon` lookup → shm upload.

**Phase 5 — Polish**
Fractional scale + viewporter, multi-monitor bar placement (`xdg-output`), config hot-reload, systemd user units / supervisor, crash-respawn, docs.

**Phase 6 (optional) — wgpu renderer** behind the `Renderer` trait for animations.

---

## 8. Key Dependency Choices (crate level)

| Concern | Crate |
|---|---|
| Wayland client | `wayland-client`, `wayland-protocols`, `wayland-scanner`, `wayland-egl` |
| Event loop | hand-rolled or `smithay-client-toolkit` (v1: hand-rolled is fine and instructive) |
| D-Bus | `zbus` (async, no GLib) |
| Rendering | `tiny-skia` + `swash` + `fontdb`; later `wgpu` |
| Async | `tokio` (ipc/notifd) — bar may stay sync for simplicity |
| Config/serde | `toml`, `serde` |
| CLI | `clap` |
| Spawning | `std::process` / `tokio::process` |

## 9. Risks & Mitigations

- **No stable notification protocol** → D-Bus `org.freedesktop.Notifications` (widely implemented); document the choice.
- **Layer-shell vs. compositor assumptions** → test against both Sway and a bare wlroots reference; handle configure events defensively.
- **CPU spinning in the event loop** → mandatory frame callbacks + fd poll with timeout; benchmark with `perf` in Phase 1, not later.
- **Scope creep into compositor features** (tiling, decoration) → hard boundary: shell processes never touch window management; they only use layer-shell/popups.

---

**TL;DR:** cargo workspace with `shell-core` + three client binaries (bar, launcher, notifd) talking to the compositor purely through layer-shell/xdg-popup and to each other through a JSON-over-Unix-socket bus; notifications via D-Bus `org.freedesktop.Notifications`; software rendering with tiny-skia behind a renderer trait; build bar → IPC → notifd → launcher in that order so each phase ships something demonstrable.

### Answer B

# Rust Wayland Desktop Shell Architecture
## wlroots-based Compositor: Status Bar, Launcher, Notification Daemon

---

## 1. High-Level Process Structure

```
┌─────────────────────────────────────────────────────────┐
│                  Compositor (wlroots)                   │
│         (seats, output, XWayland, scene graph)          │
│                                                         │
│  ┌──────────────────────────────────────────────────┐   │
│  │        Layer Surface Manager                     │   │
│  │  manages z-ordering / exclusivity zones          │   │
│  └──────────────────────────────────────────────────┘   │
└────────┬──────────────┬──────────────┬──────────────────┘
         │ Wayland      │ Wayland      │ Wayland
         │ (wlr layersh)│ (xdg-shell)  │ (wlr layersh)
         │              │              │
┌────────▼─────┐ ┌─────▼────────┐ ┌───▼──────────────┐
│  status-bar  │ │   launcher   │ │ notification-d   │
│  (single     │ │  (single     │ │  (single daemon  │
│   binary)    │ │   binary)    │ │   binary)        │
└──────────────┘ └──────────────┘ └──────────────────┘
         │              │                  │
         └──────────────┴──────────────────┘
                        │
                  ┌─────▼─────┐
                  │  IPC bus  │  (D-Bus or Unix socket)
                  │  (shared  │
                  │  library) │
                  └───────────┘
```

**Process model decisions:**
- Each UI component is a **separate process** (crash isolation, independent update cycles).
- All three are **Wayland clients** of the compositor.
- The compositor itself is a separate binary (assumed already built with wlroots).
- Shared Rust crate (`shell-common`) provides IPC types, protocol constants, and utility code.

### Workspace Layout

```
desktop-shell/
├── Cargo.toml              # workspace root
├── crates/
│   ├── shell-common/       # shared: IPC types, config, logging
│   ├── status-bar/
│   ├── launcher/
│   └── notification-daemon/
└── compositor/             # wlroots-based compositor (separate concern)
```

---

## 2. Protocol Choices

### 2.1 Compositor ↔ UI Components

| Component | Protocol | Rationale |
|---|---|---|
| **Status bar** | `wlr-layer-shell` | Designed for panel/bar placement on output edges; compositor reserves space via exclusive/fullscreen zones |
| **Notification daemon** | `wlr-layer-shell` | Popups positioned as overlays; uses exclusive or overlay zones |
| **Launcher** | `wlr-layer-shell` (or `xdg-shell` popup) | Center-screen overlay; layer-shell overlay zone works well |

All three use **layer-shell**, making them "shell" surfaces that the compositor treats specially.

### 2.2 Inter-Component IPC

| Option | Pros | Cons |
|---|---|---|
| **D-Bus** | Standard, language-agnostic, async, well-tooled in Rust via `zbus` | Heavy dependency; may not be desired in minimal setup |
| **Unix domain sockets** | Lightweight, no deps, full control | Must design own serialization/protocol |
| **Pipe-wire (Wayland native)** | Elegant but complex | Overkill for component-to-component |

**Recommendation: Unix domain sockets** with a tiny message protocol (serde + bincode or JSON). Rationale:
- Minimal external dependencies
- Fits the "minimal shell" philosophy
- Each daemon exposes a socket; others connect as clients
- Easy to swap for D-Bus later via a trait abstraction

```rust
// crates/shell-common/src/ipc.rs
pub enum ShellMessage {
    // notification-daemon → status-bar
    NotificationCountChanged { visible: usize },
    NotificationAction(NotificationAction),
    
    // launcher → compositor (via compositor's IPC, if needed)
    LaunchCommand { app_id: String },
    
    // status-bar → launcher
    OpenLauncher,
    
    // generic
    Subscribe(ChannelId),
    Unsubscribe(ChannelId),
}
```

### 2.3 System Interfaces (via D-Bus, unavoidable)

These are external dependencies the shell needs:

- **NetworkManager** (via D-Bus) → network status for status bar
- **UPower** (via D-Bus) → battery level for status bar
- **freedesktop notifications** (`org.freedesktop.Notifications`) → notification daemon implements this spec
- **Systemd/logind** → session/login state (optional)

Use `zbus` crate for all D-Bus interactions.

---

## 3. Rendering Strategy

### 3.1 Renderer Choice

**`smithay-client-toolkit` (sctk) + `wgpu` + `tiny-skia` or `wgpu` renderer**

Two viable approaches:

#### Option A: wgpu + winit (GPU-accelerated)
- Full GPU rendering via `wgpu`
- Best for animations, custom shaders
- Heavier; more complex state management
- Good if launcher has fancy visual effects

#### Option B: Software rendering via `tiny-skia` or `softbuffer` + `winit`
- CPU rendering to a shared buffer
- Submitted to compositor via `wl_shm`
- Simpler, faster to build
- Perfectly adequate for a status bar and notifications

**Recommendation: Start with Option B (shm + tiny-skia), migrate to wgpu later if needed.**

### 3.2 Rendering Pipeline (per component)

```
Event loop (winit or sctk event loop)
    │
    ▼
State update (data from IPC, D-Bus signals, config)
    │
    ▼
Render to buffer (tiny-skia / wgpu)
    │
    ▼
wl_surface::commit() → compositor
```

### 3.3 Widget/UI Framework

Avoid heavy GUI frameworks. Options:

| Approach | Verdict |
|---|---|
| **Druid** | Rust-native, data-driven, but not Wayland-integrated; would need custom wl_surface backend |
| **Dioxus** | Web-like; overkill for simple widgets |
| **Custom immediate-mode renderer** | Best fit — each widget is a draw call to tiny-skia |
| **`iced`** | Rust GUI framework; could work with wgpu backend but heavyweight |

**Recommendation: Build a thin immediate-mode widget layer on top of `tiny-skia`.** For a status bar (text + icons + click areas) and notifications (text + buttons), a custom renderer is simpler and more performant than any framework.

```rust
// crates/shell-common/src/render/mod.rs
pub struct RenderContext {
    surface: Surface,        // tiny-skia surface
    allocator: ...
}

pub trait Widget {
    fn render(&self, ctx: &mut RenderContext, rect: Rect);
    fn handle_input(&mut self, input: &Input) -> InputResponse;
}
```

### 3.4 Fonts & Icons

- **Fonts**: Load `.ttf`/`.otf` via `ttf-parser` or use `fontdb` + `rust-fonttype`. Render via tiny-skia's text API.
- **Icons**: Either embedded SVG (via `resvg` or `usvg`) or a bundled icon font (Nerd Fonts / Font Awesome). Icon font is simpler for a bar.
- **CJK support**: Use `fontconfig` to discover system fonts; fall back to bundled Noto Sans CJK.

---

## 4. Detailed Component Architecture

### 4.1 Status Bar (`status-bar`)

```
status-bar/
├── src/
│   ├── main.rs          # winit/sctk event loop, layer-shell surface
│   ├── config.rs        # TOML config: modules, fonts, colors, bar position
│   ├── modules/         # each module is a struct implementing Widget
│   │   ├── clock.rs
│   │   ├── battery.rs
│   │   ├── network.rs
│   │   ├── workspaces.rs
│   │   └── tray.rs      # (optional, complex: StatusNotifierItem)
│   ├── ipc_client.rs    # connects to notification-daemon, launcher
│   └── dbus.rs          # UPower, NetworkManager connections
└── Cargo.toml
```

- **Redraw policy**: Tick-based (e.g., 10 Hz) + on-demand (IPC events, D-Bus signals). Only re-render when dirty.
- **Layout**: Horizontal strip. Modules are left/center/right-aligned. Flexible spacers.
- **Interaction**: Click → send IPC to launcher or trigger actions.

### 4.2 Launcher (`launcher`)

```
launcher/
├── src/
│   ├── main.rs          # overlay surface, keyboard input grab
│   ├── search.rs        # fuzzy search over .desktop files + running apps
│   ├── app_index.rs     # scan ~/.local/share/applications, /usr/share/applications
│   ├── results.rs       # filtered/sorted result list
│   ├── renderer.rs      # search box + result list rendering
│   └── config.rs
└── Cargo.toml
```

- **Keyboard**: Grabs keyboard via `zwp_input_method_v2` or compositor's keyboard shortcut (e.g., Super+D → compositor sends signal → launcher appears).
- **Search**: Simple fuzzy matching (e.g., `fuzzy-matcher` or `nucleo` crate) over app names and keywords.
- **Actions**: Execute `.desktop` file `Exec` line, or send IPC to compositor for workspace actions.
- **Dismiss**: Escape key or click outside → hide surface.

### 4.3 Notification Daemon (`notification-daemon`)

```
notification-daemon/
├── src/
│   ├── main.rs
│   ├── dbus_service.rs  # implements org.freedesktop.Notifications
│   ├── store.rs         # in-memory + optional SQLite for history
│   ├── popup.rs         # layer-shell popup rendering
│   ├── rules.rs         # per-app notification rules, urgency handling
│   └── config.rs
└── Cargo.toml
```

- **D-Bus service**: Implements `org.freedesktop.Notifications` spec fully (Notify, CloseNotification, GetCapabilities, etc.).
- **Popup rendering**: Each notification is a layer-shell popup surface. Stacked or queued.
- **Auto-dismiss**: Configurable timeout per urgency level. Critical notifications persist.
- **Actions**: Inline buttons (e.g., "Reply", "Open") → execute via `.desktop` or IPC.

---

## 5. Data Flow Diagram

```
  UPower ──D-Bus signal──► status-bar (battery module)
  NetworkManager ─D-Bus signal──► status-bar (network module)
  Compositor ─IPC (socket)──► status-bar (workspace count)
  
  App ──D-Bus (freedesktop.Notifications)──► notification-daemon
  notification-daemon ─IPC──► status-bar (update notification count)
  
  User (Super+D) ──compositor hotkey──► launcher (show)
  launcher ──IPC──► compositor (launch app / switch workspace)
  
  status-bar click ──IPC──► launcher (open)
```

---

## 6. Key Rust Crates

| Crate | Purpose |
|---|---|
| `smithay-client-toolkit` (sctk) | Wayland client, event loop, layer-shell |
| `wayland-client` / `wayland-protocols` | Low-level Wayland bindings |
| `winit` | Optional windowing/event handling |
| `tiny-skia` | CPU 2D rendering |
| `softbuffer` | Buffer management for shm submission |
| `zbus` | D-Bus (async, futures-based) |
| `tokio` | Async runtime (for D-Bus + IPC) |
| `serde` + `toml` | Config parsing |
| `tracing` | Structured logging |
| `notify` | Filesystem watcher (for app index) |
| `fuzzy-matcher` or `nucleo` | Fuzzy search in launcher |
| `ttf-parser` / `fontdb` | Font loading |

---

## 7. Build Order (Phased)

### Phase 0 — Foundation (Week 1)
1. Set up workspace, `shell-common` crate with IPC types, config loading, logging.
2. Build the **IPC abstraction** (Unix socket server/client with `ShellMessage` serialization).
3. Build a minimal **render harness**: `tiny-skia` surface → `wl_shm` → `wl_surface::commit()`. Verify it draws a colored rectangle on screen.
4. Verify **layer-shell** integration: create a layer-shell surface via sctk, position it.

### Phase 1 — Status Bar (Week 2–3)
5. Build the **event loop** with sctk + winit. Handle Wayland events, redraw on dirty flag.
6. Implement **widget trait** and basic text rendering (font loading, glyph rasterization).
7. Build **clock module** (simplest — just `chrono` + tick).
8. Add **workspace module** (compositor IPC for current/focus workspace).
9. Add **battery module** (UPower D-Bus).
10. Add **network module** (NetworkManager D-Bus).
11. Add **click handling** (pointer input → IPC to launcher).
12. Add **config reload** (SIGHUP or inotify on config file).

### Phase 2 — Notification Daemon (Week 4–5)
13. Implement `org.freedesktop.Notifications` D-Bus service using `zbus` (Notify, Close, GetCapabilities, GetServerInformation).
14. Build **popup rendering** — layer-shell overlay for a single notification.
15. Add **notification queue** — multiple notifications stacked or queued.
16. Add **auto-dismiss timers** per urgency level.
17. Add **IPC to status-bar** — publish visible notification count.
18. Add **action buttons** — parse notification actions, execute on click.
19. Add **config** — positioning, timeout overrides, per-app rules.

### Phase 3 — Launcher (Week 6–7)
20. Build **overlay surface** — keyboard grab, centered, modal.
21. Build **app indexer** — scan `.desktop` files, parse `Name`, `Exec`, `Icon`, `Keywords`. Watch for changes via `notify`.
22. Implement **fuzzy search** over indexed apps.
23. Build **result list UI** — scrolling, selection highlighting, keyboard navigation (Up/Down/Enter/Escape).
24. Add **app launching** — parse and execute `.desktop` `Exec` line.
25. Add **hotkey integration** — compositor sends IPC to show/hide launcher.
26. Add **icon rendering** (from `.desktop` Icon field, fallback to generic).

### Phase 4 — Polish & Integration (Week 8)
27. Cross-component IPC wiring (notification count in bar, launcher trigger from bar).
28. Theme system — shared color/font config via `shell-common`.
29. Error handling, crash recovery (systemd service restart).
30. Performance profiling — ensure <5ms render time per frame.
31. Documentation and packaging.

---

## 8. Critical Design Decisions Summary

| Decision | Choice | Why |
|---|---|---|
| Process model | Separate processes per component | Crash isolation, independent lifetimes |
| Surface protocol | `wlr-layer-shell` for all three | Purpose-built for shell UIs |
| IPC | Unix domain sockets + serde | Lightweight, no external deps |
| Rendering | `tiny-skia` + `wl_shm` (initially) | Simple, fast to build, no GPU requirement |
| UI framework | Custom immediate-mode widgets | Minimal overhead, full control |
| D-Bus | `zbus` (async) | Required for system integration; best Rust D-Bus lib |
| Config | TOML files in `~/.config/desktop-shell/` | Human-readable, Rust-friendly |
| Build order | Bar → Notifications → Launcher | Bar is simplest; notifications teach D-Bus service pattern; launcher builds on IPC patterns from both |

This architecture keeps each component small (~2–5k lines), independently testable, and composable. Start simple, add wgpu rendering or D-Bus IPC later if scale demands it.

### Answer C

I don't have file-write tools in this session, so here's the complete plan inline. You can save it as-is if you want it on disk.

# Architecture: Rust Wayland Desktop Shell (wlroots-based)

## 1. Goals & Scope

A desktop shell consisting of:

| Component | Role |
|---|---|
| **Compositor** (`shell-core`) | wlroots-based Wayland server: outputs, input, window management, rendering |
| **Status bar** (`shell-bar`) | layer-shell panel: workspaces, clock, tray, system indicators |
| **Launcher** (`shell-launcher`) | keyboard-driven app/window/file launcher |
| **Notification daemon** (`shell-notify`) | org.freedesktop.Notifications service + popup rendering |

## 2. Process Structure

**Recommended: 4 processes, one Cargo workspace.**

```
shell-core (compositor) ── owns wlroots event loop, all Wayland connections
shell-bar               ── Wayland client (layer-shell + xdg-popups)
shell-launcher          ── Wayland client (layer-shell overlay)
shell-notify            ── Wayland client (layer-shell overlay) + D-Bus service
```

**Why separate processes instead of one binary:**
- **Fault isolation**: a launcher crash or OOM in the bar can't take down the compositor or lose your session.
- **Independent iteration**: you rebuild/restart the bar in milliseconds while the compositor keeps running.
- **Crash-safe restart**: the compositor can respawn UI processes (systemd-style supervision inside `shell-core`, or just document it).
- **Matches ecosystem reality**: waybar, dunst, rofi, eww are all separate clients. Existing tooling and expectations (autostart via `~/.config/.../autostart`, XDG) already assume this.

**Why not one process with internal UI crates:** tempting (zero IPC latency, shared state), but wlroots' event loop is strictly single-threaded, so UI work must be IPC'd or thread-marshalled anyway — you end up building the same IPC layer, plus you lose isolation. Only revisit this if you later embed a *background* renderer inside the compositor.

**Process supervision & startup:** `shell-core` spawns the UI processes at startup from its config (`exec` list), monitors child exit, and restarts with backoff. Autostart handled by the display manager (or a simple `shell-session` launcher script that sets `WAYLAND_DISPLAY`/`XDG_CURRENT_DESKTOP` and execs the compositor).

## 3. Protocols

### 3.1 Wayland protocols the compositor must implement/support (server side)

**Required tier (v1):**
- `xdg-shell` (stable) — normal app windows
- `xdg-decoration` v6 — server-side decoration (borders/shadows) so legacy clients still look right
- `layer-shell` — the backbone of the shell: panel/overlay/background surfaces with exclusive zones, anchoring, keyboard interactivity modes
- `pointer-constraints`, `pointer-gestures` — smooth UX, launcher drag
- `keyboard-shortcuts-inhibit` — let the launcher/overview grab the keyboard
- `primary-selection` — clipboard without an X server
- `xdg-output` — per-output identity
- `subsurface` — for future popup/compositing features

**High-value tier (v2):**
- `viewporter` + `fractional-scale` — fractional scaling done right
- `input-method` v3 / `text-input` v3 — IME support (or defer to XWayland + ibus)
- `xdg-activation` — security-sensitive focus stealing (launcher → app)
- `screencopy` v1 — screenshots, and enables testing
- `gamma-control`, `output-management` (beta) — brightness/color
- `idle-inhibit`, `input-inhibit` — media players, screen lockers
- `xdg-system-bell`

**Shell-extension tier (v3, custom or wlr-namespace):**
- `wlr-foreign-toplevel-management` — window list for the launcher/overview
- `wlr-input-inhibitor`, `wlr-lock` if you build a lockscreen
- Custom `shell-state` protocol (see §5) to push workspace/focus/battery events to UI processes

**External-facing (host these as server):**
- `zwlr_layer_shell_v1` (as above)
- XWayland: optional, big compatibility win, adds a lot of code — build it *last*, phase 8.

### 3.2 Protocols the UI components implement (client side)

- **Notification daemon**: `org.freedesktop.Notifications` D-Bus service. Implement the full spec surface early: `Notify`, `CloseNotification`, `GetServerInformation`, `GetCapabilities`, actions, hints (`urgency`, `resident`, `suppress-notification`), timeout/expire semantics. This is what every app actually talks to.
- **Tray**: `org.kde.StatusNotifierWatcher` + `StatusNotifierItem`. The bar hosts the watcher; items render as layer-shell popups near the tray icon. (This is the least-specified, most annoying protocol — budget real time for KDE/GNOME app quirks.)
- **Launcher**: consumes `wlr-foreign-toplevel-management` for window search; launches apps via XDG desktop entries.

### 3.3 Not protocols, but design decisions

- **Text input**: use `libinput` + `xkbcommon` directly; don't hand-roll keymaps.
- **Config**: TOML (or KDL) with `inotify` hot-reload; validate and atomically swap the live config object.

## 4. Rendering

Two independent rendering stacks — don't conflate them:

### 4.1 Compositor rendering (`shell-core`)

- **GPU stack**: EGL + GLES2 via `wlr_renderer` (bindings crate: `wlroots` crate, or vendored bindings via `bindgen`). Keep a software `pixman` fallback path for headless/CI (`WLR_BACKENDS=headless`).
- **Scene graph**: wlroots scene graph (`wlr_scene` is now integrated into wlroots 0.17+ — use it; don't use the old `wlr_output_layout` + manual `wlr_scene` shims). Every window is a scene node; the compositor walks the tree each frame.
- **Damage tracking**: `wlr_dam`/scene damage tracking — only re-render damaged regions; critical for battery life on a laptop.
- **Direct scanout**: for fullscreen video, hand the DRM FB to the output (`wlr_output` `scanout` API / `drm` plane assignment) and bypass compositing. Detect via `xdg-shell` fullscreen + opaque.
- **Buffer handling**: `wlr_allocator` (GBM), handle DRM FB modifiers for zero-copy import; support `wp_presentation`-like timing later.
- **Text**: the compositor itself needs almost no text (just decoration titles) — use `pango` via C bindings only if you decorate with text; prefer a minimal font renderer (`swash` + `fontdb`) to keep the compositor dependency-light.

### 4.2 UI component rendering (bar/launcher/notify)

**Recommendation: `egui`/`eframe` with `wgpu` backend, rendered into layer-shell surfaces.**

Why egui over alternatives:
- Immediate mode = trivially easy for panels, overlays, animated notifications; no widget-tree plumbing.
- Pure Rust, no Cairo/GTK dependency chain (important: a bar that pulls in GTK is heavy and hard to sandbox).
- `wgpu` gives you GPU text via `egui`'s font system (use `fontdb` + your own shaping, or `egui`'s built-in).
- Animations (launcher fade, notification slide-in) are just state changes per frame.

Alternatives considered:
- **Cairo/Pango** (waybar's stack): excellent text shaping, but C dependencies and retained-mode code is more work for dynamic UIs.
- **iced**: retained, nice, but heavier and less suited to tiny always-on panels.
- **Webview**: rejected — memory footprint, latency, complexity.

**Text shaping for the bar** (if egui's default fonts aren't enough): `swash` + `fontdb` + `rustybuzz` for HarfBuzz-quality shaping in pure Rust, cached glyph atlases in a `wgpu` texture.

**Layer-shell details for UI processes:**
- Bar: `LayerSurface` on `Bottom`/`Top`, `Anchor` left/right, exclusive zone so windows reserve space; auto-hide via `KeyboardInteractivity::OnDemand` + a margin animation.
- Launcher/notifications: `Overlay` layer, full-screen or anchored, `KeyboardInteractivity::Exclusive` for the launcher.
- Compositor must implement exclusive-zone negotiation correctly (the #1 source of "my bar overlaps windows" bugs).

### 4.3 Vsync & frame scheduling

- Drive UI redraws off `wl_surface` frame callbacks / `xdg-surface` damage; never busy-loop.
- Compositor: render on `wlr_output` frame events (`frame` listener), not a timer.
- Notifications: re-render only on state change + animation ticks (use a ~60Hz timer *only* while animating).

## 5. IPC Between Components

Three channels, each with a clear owner:

### 5.1 Compositor ↔ everything: Unix domain socket, i3-IPC-compatible JSON

`shell-core` listens on `$XDG_RUNTIME_DIR/shell/ipc_0` (versioned socket path). Protocol: JSON lines, request/response + event subscription (exactly like i3-IPC — reuse the message shapes so `i3-msg`-style clients and existing tools work).

Events pushed: `workspace`, `window`, `binding`, `barconfig_update`, `shutdown`, plus shell-specific: `output`, `notification`, `volume`, `battery`, `theme`.

Commands: `focus`, `move`, `resize`, `layout`, `workspace`, `fullscreen`, `exec`, `reload`, `get_workspaces`, `get_tree`, `kill`.

**This single socket serves the bar, launcher, notify daemon, and a future `shell-msg` CLI.** The launcher uses it for the window list *instead of* (or in addition to) `foreign-toplevel` — one source of truth.

Rust side: `tokio` (or `smol`) with a `UnixListener`, one task per connection, `serde`/`serde_json`. Keep the compositor's wlroots thread separate: the IPC listener runs on its own thread and forwards commands into the wlroots loop via a channel/`wl_event_loop` wake pipe (`wl_event_loop_add_fd`).

### 5.2 Notification/tray/activation: D-Bus session bus

- `shell-notify` owns `org.freedesktop.Notifications` (via `zbus` or `dbus-crossroads`).
- `shell-bar` owns `org.kde.StatusNotifierWatcher`.
- Compositor publishes `org.freedesktop.LogControl`-adjacent stuff only if needed; otherwise let UI processes read `upower`/`pactl` directly via D-Bus rather than proxying through the compositor.

Use **`zbus`** (pure Rust, async, no C deps) over `dbus` crate.

### 5.3 Compositor → UI: layer-shell + custom `shell-state` protocol

For state that must arrive *without* a client polling (e.g., "workspace 3 changed on output 2"), define a tiny custom protocol or just reuse the IPC socket events. Prefer the IPC socket — fewer protocols to maintain, and layer-shell `configure` events already carry zone/size changes.

### 5.4 Security notes

- Socket permissions: `0600`, owned by the session user. Validate that connecting clients are the session user (check `SO_PEERCRED`).
- `xdg-activation` tokens: the launcher must request activation before focusing another app's window; never allow silent focus stealing.
- Never expose raw window-move/focus to unauthenticated peers.

## 6. Rust Crate Layout

```
shell/                      # Cargo workspace
├── crates/
│   ├── shell-core/         # wlroots compositor library
│   │   ├── src/backend/    #   libinput, xkbcommon, EGL, DRM
│   │   ├── src/scene/      #   scene graph, damage, direct scanout
│   │   ├── src/protocols/  #   xdg-shell, layer-shell, decoration, ...
│   │   └── src/ipc/        #   i3-IPC server
│   ├── shell-server/       # thin binary: main() + config load
│   ├── shell-bar/          # egui panel client
│   ├── shell-launcher/     # egui overlay client
│   ├── shell-notify/       # egui popup + D-Bus service
│   ├── shell-ipc/          # shared types: serde structs for the IPC protocol
│   ├── shell-config/       # TOML schema, hot-reload
│   └── shell-protocols/    # build.rs: wayland-scanner generated bindings
├── assets/                 # fonts, icons, shaders
└── Cargo.toml              # workspace
```

Key shared crates: `wlroots` (bindings), `smithay-clipboard` (if using smithay helpers) or hand-rolled `primary-selection`, `wgpu`+`egui`, `zbus`, `tokio`, `serde`, `tracing`, `thiserror`, `notify` (config reload), `fontdb`/`swash`.

**Generated protocol code**: one `shell-protocols` crate with a `build.rs` running `wayland-scanner` against the XML from `wayland-protocols` + `wlroots` repos, exposing typed `wl_registry`-based client/server structs. This is the single biggest source of boilerplate; automate it day one.

## 7. Build Order

Each phase ends with something runnable and testable. Don't skip the spikes.

**Phase 0 — Spikes (1–2 weeks, throwaway code OK)**
1. Get `wlroots` + EGL rendering a single red square with `xdg-shell` on a real GPU and on `headless` backend.
2. Render an egui frame into a layer-shell surface from a tiny client.
3. Verify `wlroots` Rust bindings quality; if poor, decide: vendored `bindgen` bindings vs. switching the compositor core to `smithay` (pure Rust) while keeping the rest of the plan. *This is the highest-risk decision in the project — resolve it here.*

**Phase 1 — Compositor skeleton**
- Output management (`xdg-output`, modes), libinput + xkbcommon, focus tracking, pointer/keyboard events, scene graph, damage tracking, basic tiling/floating window management with `xdg-decoration`.
- Exit criterion: run `weston-terminal`/`alacritty`, move windows, switch focus, no crashes on resize.

**Phase 2 — Layer-shell host + exclusive zones**
- Implement `layer-shell` server-side correctly (anchors, zones, stacking, keyboard interactivity).
- Exit criterion: a dummy panel reserves space; windows never overlap it.

**Phase 3 — IPC daemon + CLI**
- i3-IPC-compatible socket server, `shell-msg` CLI.
- Exit criterion: `shell-msg workspace 2` works; `get_tree` returns sane JSON.

**Phase 4 — Status bar**
- egui panel client: workspaces (from IPC events), clock, tray host (`StatusNotifierWatcher`), volume/battery via D-Bus.
- Exit criterion: bar survives compositor restart, tray icons from real apps render.

**Phase 5 — Notification daemon**
- `org.freedesktop.Notifications` service + egui overlay popups with animation.
- Exit criterion: `notify-send` works; actions, urgency, timeouts, Do-Not-Disturb all behave.

**Phase 6 — Launcher**
- egui overlay: fuzzy app search over `~/.local/share/applications` + XDG dirs, window search via IPC/foreign-toplevel, keyboard nav, `xdg-activation`.
- Exit criterion: launch an app by name, switch windows by typing.

**Phase 7 — Polish & correctness**
- Fractional scaling (`viewporter`), direct scanout, `idle-inhibit`, `primary-selection` clipboard, session restore, config hot-reload, `screencopy`-based screenshot tooling.
- Headless CI: run the whole shell under `WLR_BACKENDS=headless` + `screencopy` to assert rendering in CI.

**Phase 8 — Optional/expensive**
- XWayland support, `output-management`, lockscreen (`wlr-lock`), overview/workspace grid, theming engine.

## 8. Key Risks & Mitigations

| Risk | Mitigation |
|---|---|
| `wlroots` Rust bindings quality/age | Phase 0 spike; fallback to smithay for the core, keep architecture identical |
| wlroots event loop is single-threaded, not `Send` | All wlroots state behind one thread; IPC/D-Bus on other threads, communicate via channels + `wl_event_loop_add_fd` wake pipe |
| Layer-shell exclusive-zone bugs | Test with multiple outputs + auto-hide from day one of Phase 2 |
| Tray spec (StatusNotifier) chaos | Isolate in `shell-bar`; support the common subset; document limitations |
| Focus stealing / security | `xdg-activation` tokens; `SO_PEERCRED` checks on IPC socket |
| Text shaping quality | `swash`+`rustybuzz` early, don't retrofit |

---

**TL;DR**: 4 processes (compositor + bar + launcher + notify) in one Cargo workspace; compositor on wlroots with EGL/GLES2 + scene graph + damage tracking; UI components as egui/wgpu layer-shell clients; compositor exposes an i3-IPC-compatible Unix socket as the single internal control plane, D-Bus (`zbus`) for notifications/tray/activation; build compositor → layer-shell → IPC → bar → notify → launcher → polish, with a Phase-0 spike to validate the wlroots bindings vs. smithay decision before committing.

### Answer D

I have enough context. The workspace is empty (only Pi agent config under `.home/`), so this is a greenfield architecture plan. There's no file-write tool available in this session, so I'll deliver the plan directly here as the deliverable document.

---

# Architecture Plan: Rust Wayland Desktop Shell (wlroots target)

## 0. Scope & framing

A "desktop shell" here is the set of user-facing Wayland **clients** that sit on top of a wlroots compositor (sway, river, wayfire, etc.): a status bar, app launcher, notification daemon, lock screen, and a session daemon that ties them together. The shell **consumes** Wayland protocols; it does not implement a compositor. The single most important constraint is that wlroots compositors expose a rich but **wlroots-specific** protocol surface (layer-shell, foreign-toplevel, sway-ipc), so the design must lean on those while keeping a portability seam.

### Recommended stack at a glance

| Concern | Recommendation | Why |
|---|---|---|
| Language / build | Rust, one Cargo workspace, `shell-core` lib + per-component binaries | Crash isolation, shared types, independent restart |
| Wayland client | `smithay-client-toolkit` (sctk) over `wayland-client` + `wayland-protocols` | Battle-tested event loop, layer-shell/pointer/keyboard plumbing |
| Compositor state | `sway-ipc` (i3-IPC JSON) + `wlr-foreign-toplevel-management` | Workspaces, focus, window list |
| Rendering | `wgpu` for effects/launcher; `cairo-rs`+`pango` (CPU→`wl_shm`) for text-heavy bar | Pragmatic split; Pango gives best text shaping |
| IPC | D-Bus via `zbus`; one `shelld` owning `org.shell.Session` | Reuses existing tooling, pub/sub + methods, no custom protocol |
| Config | TOML in `$XDG_CONFIG_HOME/shell/` | Simple, hot-reloadable |

---

## 1. Process structure

**Recommendation: separate processes, one Cargo workspace, a shared `shell-core` library, plus a small session daemon.**

```
shell-core/        # shared lib: config, theming, IPC types, D-Bus helpers, logging
shelld/            # session daemon (persistent) — IPC hub, power, lock trigger
shell-bar/         # status bar (one surface per output)
shell-launcher/    # app launcher (on-demand, spawned by hotkey)
shell-notifd/      # notification daemon (persistent)
shell-lock/        # lock screen (on-demand, security-sensitive)
```

Why separate processes rather than one binary or one monolith:

- **Crash isolation** — a bug in the launcher or a tray item can't take down notifications or the bar. This matters because shell components parse untrusted-ish input (.desktop files, notification text, tray D-Bus messages).
- **Matches wlroots philosophy** — compositors are minimalist and compose independent clients (sway + swaybar + swaymsg). A shell should do the same.
- **Independent lifecycle** — the launcher is ephemeral (spawned per hotkey), the bar and notifd are persistent, the lock is transient. Separate binaries model this cleanly.
- **Resource limits & restart** — each can be restarted or limited independently.

Process lifetimes:

| Process | Lifetime | Started by |
|---|---|---|
| `shelld` | Persistent, session-long | Compositor `exec_once` / systemd user unit |
| `shell-notifd` | Persistent | `shelld` or compositor `exec` |
| `shell-bar` | Persistent, one instance managing N outputs | `shelld` or compositor `exec` |
| `shell-launcher` | Ephemeral, per invocation | Compositor keybinding (`exec shell-launcher`) |
| `shell-lock` | Ephemeral, on lock event | `shelld` (idle/hotkey) or keybinding |

Supervision: prefer the **compositor's own `exec`/`exec_once`** config lines (sway supports this) or **systemd user units**. `shelld` can also fork/monitor children, but don't make `shelld` a hard single point of failure for the bar/notifd — let the compositor or systemd own them.

---

## 2. Wayland protocols

The shell is a **client**. Protocols split into three groups.

### 2.1 Surface & input (required)
- **`xdg-shell`** — normal top-level/popup surfaces (launcher window, optional non-layer-shell notifications).
- **`wlr-layer-shell`** — the cornerstone for wlroots. Used for the **bar** (anchored to output edge, exclusive zone so it reserves space), **notification overlays**, and **lock screen**. Supports `keyboard_interactive` for the launcher/lock.
- **`wl_output` / `xdg-output`** — per-monitor geometry and scale; drives one-bar-surface-per-output.
- **`wl_seat` + pointer/keyboard** — via sctk.

### 2.2 Compositor state & window management
- **`wlr-foreign-toplevel-management`** — enumerate and focus windows (window title in bar, window search in launcher). Works across wlroots compositors.
- **`sway-ipc`** (i3-IPC-compatible JSON over `$SWAYSOCK`) — workspaces, focus changes, window commands, subscriptions. sway-specific but the richest source. river has `river-control`; abstract both.
- **`wlr-output-management`** — optional, for a display-configuration UI.

### 2.3 Visual & polish
- **`xdg-decoration`** — borderless/rounded corners for launcher and notifications.
- **`wp_fractional_scale` / `viewporter`** — correct fractional scaling.
- **`wlr-screencopy`** — lock-screen blur, screenshot preview.
- **`ext-idle-notify`** — lock-on-idle.
- **`wlr-gamma-control`** — night light.
- **`zwp_input_method`** — optional on-screen keyboard.

### Portability seam
Define a `CompositorBackend` trait in `shell-core`:

```rust
#[async_trait]
trait CompositorBackend {
    async fn workspaces(&self) -> Vec<Workspace>;
    async fn subscribe_focus(&self) -> impl Stream<Item = FocusEvent>;
    async fn focused_window(&self) -> Option<WindowInfo>;
    async fn close_window(&self, id: WindowId) -> Result<()>;
    async fn goto_workspace(&self, name: &str) -> Result<()>;
}
```

Implementations: `SwayIpcBackend`, `ForeignToplevelBackend` (generic fallback), later `RiverControlBackend`, `HyprlandBackend`. This keeps the wlroots-first design but avoids hard-coding sway everywhere.

> Note: the shell does **not** implement server-side Wayland protocols. `org.freedesktop.Notifications` is D-Bus, not Wayland, so it's handled in the IPC section.

---

## 3. Rendering

This is the biggest effort lever. Recommendation is a **split strategy**:

### 3.1 Bar & notifications — CPU, `cairo-rs` + `pango` → `wl_shm`
- Text-centric, mostly static, low frame rate. Pango gives best-in-class shaping (fonts, bidi, emoji, ligatures) for free; Cairo draws into a `wl_shm` buffer.
- Double-buffer with `wl_surface.commit` throttled by the **frame callback**; use **damage tracking** (`wl_surface.damage_buffer`) so only changed regions repaint.
- One layer-shell surface **per output**; reposition/resize on `wl_output` geometry changes.

### 3.2 Launcher & effects — GPU, `wgpu`
- The launcher wants fuzzy-search highlighting, smooth open/close animation, backdrop blur, rounded corners. `wgpu` + a small immediate-mode renderer (or `egui`/`iced` for v1 speed) is the right tool.
- Render to an offscreen texture, blit to the surface; animate with a simple timeline.
- Pure-Rust text via `swash` + `fontdb` if you want to avoid the Pango C dependency; otherwise keep Pango for consistency.

### 3.3 Icons & assets
- SVG via `resvg`; or an icon font. Theme tokens (colors, spacing, fonts) live in `shell-core::theme` and are loaded from TOML.

### 3.4 Scaling & HiDPI
- Honor `wl_output.scale` and `wp_fractional_scale`; render at the buffer's scale factor. Test on mixed-DPI multi-monitor early — it's a common source of bugs.

---

## 4. IPC between shell components

**Recommendation: D-Bus as the backbone, with one `shelld` daemon owning a private session name.** Avoid building a custom IPC protocol until D-Bus provably doesn't fit.

### 4.1 Standard desktop D-Bus interfaces (the shell participates in the ecosystem)

| Interface | Role | Component |
|---|---|---|
| `org.freedesktop.Notifications` | Server | `shell-notifd` |
| `org.freedesktop.ScreenSaver` | Lock/unlock | `shelld` / `shell-lock` |
| `org.freedesktop.login1` | Power (suspend, reboot, poweroff) | `shelld` |
| `org.freedesktop.UPower` | Battery | `shell-bar` |
| `org.kde.StatusNotifierWatcher` + `StatusNotifierItem` | System tray | `shell-bar` |
| `org.mpris.MediaPlayer2` | Media controls | `shell-bar` |
| `org.freedesktop.portal.*` | Optional file dialogs, etc. | as needed |

Use **`zbus`** (async, tokio/async-std/smol) for D-Bus. It's the maintained Rust D-Bus stack and integrates cleanly with an async event loop.

### 4.2 Internal shell IPC — `org.shell.Session` on D-Bus

Rather than a bespoke socket protocol, `shelld` owns a private D-Bus name (`org.shell.Session`) exposing:

- **Properties/signals** for shared state: current workspace, focus changes, notification queue updates, power profile, media now-playing.
- **Methods** for actions: `LaunchApp(id)`, `ShowNotification(...)`, `Lock()`, `GotoWorkspace(name)`, `CloseWindow(id)`.

This gives pub/sub + request/response, introspection, and tooling (`dbus-monitor`, `busctl`) for free. Components subscribe to signals instead of polling.

```
shell-bar ──subscribe──▶ org.shell.Session (shelld)
shell-launcher ──call──▶ LaunchApp / CloseWindow
shell-notifd ──signal──▶ NotificationQueued
shell-lock ◀──call────── Lock()
```

### 4.3 When a custom socket is justified
D-Bus signals are fine for workspace/focus/notification state (low-to-moderate frequency). If you later need high-frequency or low-latency updates (e.g., per-frame compositor telemetry), add a **Unix domain socket** at `$XDG_RUNTIME_DIR/shell/ipc.sock` with a compact binary protocol (`serde` + `bincode`, length-prefixed). Keep this as an **optimization layer**, not the default.

### 4.4 Threading model
- Main thread: Wayland event loop + rendering (sctk is callback/synchronous).
- Worker threads/tasks: `zbus` D-Bus (async), `sway-ipc` subscription, module subprocesses.
- Bridge worker → UI via channels + a **waker fd** inserted into the calloop/wayland loop so the UI wakes on D-Bus/IPC events.

---

## 5. Recommended build order

Each phase is independently testable and de-risks the next.

### Phase 0 — Workspace scaffolding
- Cargo workspace: `shell-core` + binary crates.
- Pin crates: `sctk`, `wayland-client`, `wayland-protocols`, `smithay-clipboard`, `wgpu`, `zbus`, `serde`, `toml`, `tracing`, `thiserror`/`anyhow`.
- TOML config loader + theme tokens in `shell-core`. Logging via `tracing`.

### Phase 1 — Notification daemon (smallest end-to-end slice)
`shell-notifd`: `org.freedesktop.Notifications` server (zbus) + layer-shell surface + Pango/Cairo rendering + queue/timeouts/actions/click handling.
**Validates:** D-Bus server, layer-shell, rendering, event loop, IPC. Do this first — it's the lowest-risk path through the whole stack.

### Phase 2 — Status bar
`shell-bar`: layer-shell bar, one surface per output, workspaces + window title (via `CompositorBackend`: sway-ipc / foreign-toplevel), clock, battery (UPower), tray (StatusNotifierWatcher), media (MPRIS).
**Validates:** output management, compositor IPC, D-Bus clients, multiple surfaces, mixed-DPI.

### Phase 3 — App launcher
`shell-launcher`: xdg-shell/layer-shell popup, `.desktop` parsing, fuzzy search (`nucleo`), keyboard nav, app spawning (inherit `WAYLAND_DISPLAY`/`XDG_CURRENT_DESKTOP`, or `systemd-run` for cgroup isolation), window search via foreign-toplevel.
**Validates:** popup/overlay, untrusted-input parsing, process spawning, input handling.

### Phase 4 — Session daemon + integration
`shelld`: own `org.shell.Session`, centralize state, power menu (login1), lock trigger, IPC hub. Wire bar/launcher/notifd to it. Config hot-reload (inotify or SIGHUP).

### Phase 5 — Lock screen (defer; security-sensitive)
`shell-lock`: full-screen layer-shell surface, PAM auth (careful — consider a privileged helper), blur via `wlr-screencopy` + `wgpu`, idle trigger via `ext-idle-notify`. **Highest risk; build last or substitute an existing locker initially.**

### Phase 6 — Polish
Theming, animations (wgpu), fractional scaling, accessibility, session startup integration (systemd user units / compositor `exec`), docs.

### Testing strategy
- **Unit:** config parsing, `.desktop` parsing, fuzzy search, D-Bus message construction, `CompositorBackend` logic with mocks.
- **Integration:** run components against a wlroots compositor. For CI, use a nested/headless wlroots compositor or `weston`/`cage`; drive with `WAYLAND_DEBUG=1` and synthetic events.
- **Visual:** screenshot via `grim`/`wlr-screencopy` and diff against golden images.
- **Manual:** a VM or nested sway session for interactive testing.

---

## 6. Key risks & open decisions

1. **Rendering choice** is the largest effort variable. The Cairo/Pango (bar) + wgpu (launcher) split is recommended, but committing to a single renderer (all-wgpu or all-Cairo) reduces surface area. Decide before Phase 1.
2. **wlroots coupling** — layer-shell, foreign-toplevel, and sway-ipc are wlroots-centric. The `CompositorBackend` trait contains this, but it's a real cost if you later target Hyprland/KDE/GNOME.
3. **Lock screen security** — PAM integration and blur require care and possibly a privileged helper. Defer and consider reusing an existing locker.
4. **D-Bus vs custom IPC** — start with D-Bus (`org.shell.Session`); only add a Unix-socket binary protocol if profiling shows D-Bus is too slow for a specific signal.
5. **Async/sync bridge** — mixing async `zbus` with sctk's synchronous loop needs the waker-fd pattern; get this right in Phase 1 and reuse it.

---

**Summary of the plan:** Build a Cargo workspace of separate processes — a persistent `shelld` session daemon, `shell-notifd`, `shell-bar`, and on-demand `shell-launcher`/`shell-lock` — sharing a `shell-core` library. As Wayland **clients**, they use `xdg-shell` + `wlr-layer-shell` for surfaces and `sway-ipc`/`wlr-foreign-toplevel` for window/workspace state, behind a `CompositorBackend` trait. Render the text-heavy bar/notifications with Pango/Cairo into `wl_shm`, and the launcher/effects with `wgpu`. Do IPC over D-Bus (`zbus`), with `shelld` owning `org.shell.Session` for pub/sub and actions, plus standard interfaces (Notifications, ScreenSaver, login1, UPower, SNI tray, MPRIS). Build in the order: scaffold → notifd → bar → launcher → shelld → lock → polish, testing each phase against a wlroots compositor.

Want me to scaffold the actual Cargo workspace and `shell-core` crate structure next, or drill deeper into any section (e.g., the `CompositorBackend` trait, the `org.shell.Session` D-Bus interface, or the rendering pipeline)?
