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

### Answer C

Now let me write the architecture plan.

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

### Answer E

The environment only provides read/search tools, so there's no filesystem to write a doc file into — the plan itself will be the deliverable, presented here in full. I've kept every claim tied to established wlroots/Wayland conventions so nothing in it depends on this box.

# Rust Wayland Desktop Shell Architecture

## 1. Executive summary

A desktop shell for a wlroots-based compositor, written as a set of small Rust processes that are **pure Wayland clients** plus one C compositor that stays deliberately minimal.

**Key decisions**

- **Compositor stays C/wlroots** (like sway/labwc): it owns window management, focus, workspaces, the `org.freedesktop.Notifications` global, and the shell protocol socket. The shell never links wlroots or the Wayland server.
- **Shell components are independent Rust processes** (status bar, launcher, notification daemon) — no shared library that links into them beyond small protocol/config/render helpers — each supervised by a systemd user service. One crash kills one widget, not the desktop.
- **Single IPC channel** — one versioned Unix socket (`$XDG_RUNTIME_DIR/myshell-shell.sock`) between the compositor and the shell components. Components never talk directly to each other; the compositor is the only source of truth for focus/workspace/window state and the sole writer of layer-shell surfaces.
- **Rendering is CPU-side** (tiny-skia + cosmic-text/fontdue into SHM via `wayland-client`), so text is crisp, startup is fast, and no GL path is needed in the clients. The compositor does normal wlroots compositing.
- **Launcher is an exclusive-input fullscreen layer-shell surface** (fuzzel-style); bar and notification cards are non-exclusive layer-shell surfaces.

```
                              ┌──────────────────────┐
   apps (notify-send, GTK, )  │   compositor (C)     │          ┌─────────────┐
   ─────────────────────────► │  wlroots: windows,   │ ──►     │ notification│
                              │  focus, workspaces,  │ IPC     │ daemon       │
                              │  layer-shell,        │ socket  │ (Rust)       │
                              │  org.fd.Notifications│ ◄──     └─────────────┘
                              │  shell.sock          │
                              └──────────────────────┘
        │  ▲                     ▲   ▲
        │  │ layer-shell       │   │  ▲ notifications (Wayland global)
        ▼  │                     │   │
   ┌─────────────────────────────────────────────────────────────┐
   │  bar (Rust)  •  launcher (Rust)  •  notification daemon      │
   └─────────────────────────────────────────────────────────────┘
```

---

## 2. Goals and non-goals

**Goals**
- Status bar: clock, workspace indicator, network/audio/battery, focus/monitor state, notification count.
- Launcher: fuzzy-filtered launch of `.desktop` applications and running windows, fullscreen exclusive-input overlay, keyboard-first.
- Notification daemon: renders `org.freedesktop.Notifications` notifications as layer-shell popups, per-monitor, with actions, timeouts, click-to-focus.
- Clean, restartable architecture: each component can crash and be re-spawned without affecting others.

**Non-goals (for this stage)**
- Audio/bluetooth management UI, screenshot tool, screen locker (though lockable later), GPU compositing of shell surfaces, and a full tiling layout in the compositor itself.

---

## 3. Process structure

Processes (all supervised by systemd user units, all Linux/wlroots):

| Process | Type | Responsibility |
|---|---|---|
| `compositor` (C, wlroots) | compositor | Own the display, input, window manager. Exposes the Wayland socket, `org.freedesktop.Notifications` global, layer-shell globals, and the shell IPC socket. **Owns all window-activation decisions.** |
| `shell-bar` | Rust binary | Layer-shell top bar. Clock, workspaces, system info (network/battery/audio via D-Bus), notification bell. Renders on demand. |
| `shell-launcher` | Rust binary | Fullscreen layer-shell overlay. Fuzzy filter, `.desktop` parsing/spawning, window activation. |
| `shell-notif-daemon` | Rust binary | Serves/forwards `org.freedesktop.Notifications` requests, renders notification cards per-monitor. |

**Shared code** (not a framework; just crates with no compositor or Wayland-server logic):

```
crates/
├── shell-protocol     # serde types + frame codec for the shell socket
├── shell-ipc          # tokio/mio Unix-socket client & server, reconnect, versioning
├── shell-config       # TOML config, validation, hot-reload
├── shell-theme        # colors/typography/spacing, load + watch
├── shell-render       # text shaping (cosmic-text), tiny-skia raster, SHM buffer mgmt
├── shell-layer        # wayland-client layer-shell surface wrapper (shared by bar/launcher/daemon)
└── shell-common       # logging, config loader wiring, signal handling, spawn helpers
apps/
├── shell-bar             → bin
├── shell-launcher        → bin
└── shell-notifications   → bin
```

Crates are `lib`; the three binaries are thin shells (init logging/config, connect to IPC, run event loop, render to layer-shell surface).

**Lifecycle**: compositor starts → systemd user session starts bar/launcher/daemon → compositor sends `system:ready` → each component subscribes and begins rendering. On exit, compositor sends `system:shutdown`; components ack, exit cleanly. On compositor restart, components lose their shell socket → wait briefly, then exit; systemd restarts them when the compositor returns. The compositor itself can restart in isolation.

```
 compositor ──(shell.sock: hello/subscribe/event/quit)──► bar (stay resident)
     │                                                    launcher (resident, hidden)
     │                                                    notif daemon (stay resident)
     │                                                    │        │
     │                                                    ▼        ▼
     │                                              wayland-client (layer-shell surfaces)
     │                                                    │        │
     └─────────────────────────────────────── (Render direct to
                organ.freedesktop.Notifications global)  compositor)
```

---

## 4. Compositor duties (C, wlroots)

The compositor only does what the shell requires plus basic window management. Everything shell-like is out of scope for the compositor.

- Create the Wayland display; register `wlr-layer-shell-unstable-v1` + `zwlr-layer-shell-unstable-v1` (+ optionally `ext-layer-shell-unstable-v1`) and `xdg-shell`.
- Track windows: focus order, workspace assignment, monitor geometry, `wl_surface` identity, app id from `xdg_surface` + `wl_shell_surface`? (Use xdg-shell: `app_id` from metadata.)
- Keybindings: launcher toggle (e.g. `Ctrl+Space`), workspace switches, fullscreen mapping. On launcher toggle, compositor sends `launcher:toggle` over the shell socket.
- Serve `org.freedesktop.Notifications` v1/v3 (see §6.2) and forward each `notify` request to the notification daemon over the shell socket.
- Serve the shell IPC socket (protocol below). Keep all state here.

**Shell socket protocol** (versioned, JSON-lines, 4-byte LE length prefix; frame sizes capped at 64 KiB):

Client → compositor:
```
{"type":"hello","name":"bar"|"launcher"|"notifications","version":3,"capabilities":["shell-ipc.v1"]}
{"type":"subscribe","events":["focus","workspace","monitors","windows","launcher"]}
{"type":"request","id":1,"cmd":"windows.list"}
{"type":"command","cmd":"activate_window","arg":{"surface_id":42}}
{"type":"command","cmd":"launcher.show"}
```

Compositor → client:
```
{"type":"hello_ack","protocol":1,"granted":["notifications","windows"]}
{"type":"event","event":"focus","payload":{"surface_id":42,"app_id":"firefox","title":"..."}}
{"type":"event","event":"workspace","payload":{"id":2,"name":"Documents","focused":true}}
{"type":"event","event":"monitors","payload":{"active":["eDP-1","HDMI-A-1"],"focused":"eDP-1"}}
{"type":"event","event":"windows","payload":{"list":[{"id":42,"app_id":"firefox","title":"...","workspace":2}]}}
{"type":"event","event":"launcher","payload":{"intent":"toggle"}}
{"type":"event","event":"notify_request","payload":{"request_id":7,"app_id":"...","summary":"...","body":"...","timeout_sec":5,"urgent":false,"actions":[{"id":0,"label":"Open"}]}}
{"type":"response","id":1,"data":{...}}
{"type":"command","cmd":"shutdown"}
```

Notifications never travel raw to clients; the compositor serves the standard global, records the request, and forwards it to the daemon. The daemon renders and reports back:

Daemon → compositor:
```
{"type":"command","cmd":"notification.ack","arg":{"request_id":7}}
{"type":"command","cmd":"notification.action_invoked","arg":{"request_id":7,"action_id":0}}
{"type":"command","cmd":"notification.close","arg":{"request_id":7}}
```

The compositor answers the client: `ack` → `org.freedesktop.Notifications.Notification.done`; action → `action_invoked` (v3).

Notification payloads are validated by the compositor (bounds: summary ≤ 256 B, body ≤ 64 KiB, ≤ 4 actions, ≤ 256 B each, image ≤ 8 MiB; anything oversized → reject with standard error). The compositor is the sole consumer of `org.freedesktop.Notifications` — clients never reach the daemon directly.

**Why the daemon gets requests via the socket rather than serving the protocol on a private socket:** clients (notify-send, GTK, Electron) always connect to the compositor's Wayland display, not to shell-internal sockets. This keeps the client story standard while keeping rendering out of the compositor.

---

## 5. Shell components in detail

### 5.1 Status bar (`shell-bar`)
- **Surface**: layer-shell, `top`, non-exclusive, height = 28–32 px (configurable), full width per monitor? Simpler: one global bar across the primary monitor (or per-monitor bar if configured). Non-interactive (no input focus), pointer events disabled.
- **Left**: workspaces (`[1 2 3 …]`), click to activate (needs `activate` → `workspace` event round trip).
- **Right**: clock (`jiff`, tz-aware, update on timer every 60s), network (`zbus` → NetworkManager: SSID + strength, or `/proc/net/wireless` fallback), battery (`zbus` → UPower: percentage, charging state), audio (`zbus` → PipeWire: volume), notification bell (icon state from last unshown notification, `notification.count`).
- **Data flow**: compositor socket (focus/workspaces/monitors) + D-Bus (system) → pure aggregation → tiny-skia raster → SHM buffer → `wl_surface.commit`. Damage-tracked, 60 fps is overkill; redraw on state change + clock tick.
- **No state of its own**: everything derives from compositor events + D-Bus signals; bar is trivially restartable.

### 5.2 Launcher (`shell-launcher`)
- **Surface**: layer-shell, fullscreen, **exclusive input**, `keyboard_interactivity = 1`, below popup layers (above windows, above bar). Like fuzzel.
- **Input**: single text field with proper text-layout preedit on Wayland; backspace/delete, Up/Down/Enter/Escape, Ctrl+n/p, history list (`$XDG_DATA_HOME/myshell/launcher-history`, capped at 100).
- **Entries**: 
  1. `.desktop` applications in `$XDG_DATA_DIRS/applications` + `$HOME/.local/share/applications` (sorted by Name), parsed per the freedesktop spec: required `Name`, `Exec`, optional `Comment`, `Icon`, `Keywords`, `Type=Application`, `Hidden=false`. Skip entries with `NoDisplay=true`.
  2. Running windows from compositor socket (`windows.list`), matched by `app_id` + `title`.
- **Filter**: fuzzy match only on `Name`/`Keywords`/`Exec` tokens (subsequence scoring or `nucleo-matcher`); show matched substring highlighted.
- **Spawn**: honor the freedesktop `Exec` spec (`%f`, `%F`, `%u`, `%U`, `%i`, `%c`, `%k`, `%%`; shell-quoting rules; field splitting). For unquoted plain launches, split by whitespace, validate, and exec via `/usr/bin/env` + `exec`. Never run via `sh -c`.
  - `Exec` must be spawned via `posix_spawn`/command spawn with `PATH` inherited. Set `APP_ID` env; pass XDG_* env vars.
- **Activation of running windows**: on Enter, send `activate_window` via shell socket; if not found (window closed since), no-op.
- **Closing**: `Escape`/`blur`/launcher spawn closes; history persisted on close; `@` socket focus/blur events from layer-shell are not reliable — close on compositor's `launcher:toggle` from compositor plus implicit close on any window focus change (when a clicked window gains focus).
- **No free text / URL-opening**.

### 5.3 Notification daemon (`shell-notifications`)
- **Surface**: one layer-shell card per active monitor (position: `top-right`/`bottom-right` per config, width ~400 px, height auto with max), `exclusive_input = 0`, `keyboard_interactivity = 0`, so users can click.
- **Queue**: incoming notifications stored per-monitor (max depth 5; FIFO drop policy, keeps the newest urgent ones). One card shown per event. Different urgency: urgent (all urgent dropped-others? no: urgent shows immediately, silent ones reuse slot).
- **Rendering**: icon (PNG/JPG/SVG→raster, capped), summary bold, body wrapped at configured width, 8px padding; actions row of buttons (v3) — each with its id, label, and `click` handler that fires the v3 action.
- **Behavior**:
  - Auto-dismiss after `timeout` seconds (v1 `timeout` = ms). `0` means no timeout? No: per spec, `0` means "unspecified default", not "never"; use the compositor/daemon default (e.g. 5s, max 30s) after summary.
  - `close` on click body/summary, via daemon → compositor → `Notification.close` (v3).
  - `Notification.action_invoked` reply for action button clicks (v3).
  - Close-on-focus change? Optionally; keep in-notification until clicked/timeout.
- **Clicks**: pointer events captured on the layer-shell surface; translate to: `close`, `action(id)`, `activate`? (activation of apps/windows is the compositor's job but the daemon asks via shell socket).
- **Input**: none (no text fields), so close the "exclusive" property.

### 5.4 Shared rendering stack (`shell-render`)
- Fonts: `cosmic-text` (harfbuzz shaping + fonts + metrics; caching per size) — better than `rustybuzz` alone, avoids writing into the stack.
- Rasterization: `tiny-skia` → 8-byte RGBA pixel buffer; atomic swap on the layer surface (double-buffer or immediate swap).
- SHM buffers: `wayland-client` + `wl_shm` (shm pool); buffers allocated once, reused across frames (hot-path: zero-copy as much as possible; avoid allocating per frame).
- Text shaping + layout: preedit/debugging disabled (this is not an input field); use straight-forward `cosmic-text` layout.
- Icons: `image` crate for PNG/JPG, `resvg` for SVG (offloaded to a worker thread — see §14).
- Theme: `shell-theme` merges config + system `gtk-4`/`~/.config/myshell/theme.toml`; SIGHUP reload.

---

## 6. Protocols and IPC in detail

### 6.1 Layer-shell

- `zwlr-layer-shell-unstable-v1` (widely supported, stable enough) with `ext-layer-shell-unstable-v1` as an opt-in upgrade path later.
- Surface configuration: `anchor` = `top` or `fullscreen`; `exclusive_input` = `0` (bar, notifications) or `1` (launcher); `keyboard_interactivity` = `0` (bar/notifications) or `1` (launcher); `margin` = 0; `size` = explicit height for bar, full size for launcher.
- `_`: Keyboard focus is granted only to launcher; bar and notifications are passive.

### 6.2 `org.freedesktop.Notifications`

- `v1`: `notify`, `Notification.close`, `Notification.body`? `get_server_information` (required), `Notification.closed`.
- `v3`: adds `actions` parameter to `notify` (v3 spec: `actions` with `string[]` labels, returns ids), and `action_invoked` / `action_invoked` to clients.
- Daemon renders the card. Actions are just user-facing labels.
- The compositor serves this global (not the daemon). Notifications that have been acked get `Notification.done`.

### 6.3 Shell socket IPC — detailed spec

Transport: `UnixStream` in `$XDG_RUNTIME_DIR/myshell-shell.sock` (mode 0600, parent dir 0700). Framing: `u32` LE length (≤ 64 KiB) + JSON (serde_json) payload. JSON for debuggability; low message rate means bincode is unnecessary. Reconnect with backoff (100 ms → 5 s); drop queued events on reconnect (compositor re-synchronizes via the `hello` → `hello_ack` flow).

Protocol surface:
- `hello` / `hello_ack`: capability handshake.
- `subscribe`: the client receives events it subscribed to, and only those.
- `request` / `response`: two-way op with `id` (for `windows.list`, etc.).
- `command`: one-way (`activate_window`, `launcher.show`).
- `event`: compositor → client, unsolicited (`focus`, `workspace`, `monitors`, `windows`, `launcher`, `notify_request`, `shutdown`).
- All events have a monotonic `seq` number so clients can detect missed frames on reconnect (a client that reconnects from a missing `seq` just resubscribes).

### 6.4 Data flow summary

**Notification**
```
app ─► Wayland socket → compositor (records notification, forwards via shell socket)
        compositor → daemon (notify_request event)
        daemon renders card (per-monitor layer-shell surface, alloc, draw, commit)
        daemon acks → compositor → app gets Notification.done
```

**Launcher flow**
```
compositor keys → launcher.toggle → compositor → shell socket {launcher:toggle}
launcher toggles its surface; compositor surface accepted with exclusive input
user types → nucleo-filter → layout
user Enter + desktop entry → launcher spawns process → closes surface
user Enter + running window → shell socket {activate_window}
```

**Bar**
```
compositor socket → bar events (focus/workspace/monitors) + D-Bus (system) → render → commit
clock tick every 60s → re-render
```

### 6.5 Security and robustness

- The shell socket is owner-only.
- The compositor validates and bounds all input from the shell socket (caps, lengths).
- The launcher validates `.desktop` Exec lines against spec rules; all spawns via `posix_spawn` w/ `PATH` env only, no shell interpolation of user-configured names.
- Notification size limits (§4). Body clamping in render to e.g. 100 lines for catastrophic payloads.
- No client-side shell ever spawns anything based on notification text.
- The launcher must never open a browser/URL from notification clicks — actions are just action ids.

---

## 7. State and persistence

```
$XDG_RUNTIME_DIR/
  myshell-shell.sock          # shell IPC (owner-only)
  myshell-bar.sock            # (unused; reserved)
$XDG_DATA_HOME/myshell/
  launcher-history.toml
  launcher-config.toml
$XDG_CONFIG_HOME/myshell/
  config.toml                  # theme, fonts, bar heights, workspace names, launcher defaults
$XDG_CACHE_HOME/myshell/
  font-cache                   # (optional; cosmic-text caches in memory)
  desktop-files-cache.toml     # parsed .desktop index; refreshed on SIGHUP
```

- Config reloaded via `SIGHUP` or `inotify` on the config dir; theme + bar layout hot-reload; launcher config reloaded on close.
- Launcher history persisted on close.
- No SQLite dependency — plain TOML/JSON.

---

## 8. Build order (the sequence you want)

Build bottom-up, each step runnable end-to-end, keeping the compositor as the integration test target.

**Phase 0 — Skeleton (2–3 days)**
- Workspace + `shell-protocol`/`shell-ipc` + `shell-config` + `shell-common`.
- Logging, config loader, signal handling, and syslog-like error surfacing.
- CI: `cargo check --workspace`, `cargo test`, `cargo clippy -- -D warnings`, `cargo audit`, `fmt`.

**Phase 1 — Compositor + bar skeleton (2 weeks)**
- Compositor C: layer-shell v1, minimal stacking/focus, `org.freedesktop.Notifications` global stub, shell socket.
- `shell-bar`: hello/ack, subscribe, focus/workspace event rendering (text + clock only).
- Exit criteria: plug a `~/.config/myshell/config.toml`, see bar with clock/workspace, `Ctrl+Space` not yet wired.

**Phase 2 — Launcher (3–4 weeks)**
- `shell-layer` crate + launcher surface (exclusive fullscreen + keyboard).
- `.desktop` parsing (spec) + fuzzy filter + spawn/exec.
- Launcher window-activation path.
- Exit criteria: `Ctrl+Space` opens launcher over a focused window; `Enter` on a `.desktop` spawns it; `Enter` on a running window focuses it; `Esc` closes; launcher restarts cleanly.

**Phase 3 — Notifications (2–3 weeks)**
- Compositor: serve `org.freedesktop.Notifications` v1/v3, forward notify over shell socket.
- Daemon: card rendering per-monitor, auto-dismiss timer, ack path back to compositor, action dispatch.
- Exit criteria: `notify-send` and a GTK desktop app show notifications to a per-monitor card with actions; clicks work; events round-trip over the socket.

**Phase 4 — Polish (ongoing)**
- Bar: network/audio/battery via `zbus` (UPower/PipeWire/NetworkManager on D-Bus), workspace click handling, notification bell.
- Themes: `shell-theme` with system GTK/settings integration; hot-reload.
- `org.freedesktop.Notifications` v4 + `ext-layer-shell` upgrades; icons; progress bars (apps can put them in body).

**Phase 5 — Packaging (1–2 weeks)**
- systemd user units + start/stop lifecycle; `systemctl --user start myshell-bar` etc.
- Install layout (`/usr/share/myshell`, `/usr/share/applications`), man-style docs, distro packaging skeleton; screenshots; install script.
- Exit criteria: bar + launcher + notifications running from a headless compositor in CI.

Through each phase, `cargo test` must pass and integration tests (§12) must be green; dogfood by using the shell.

---

## 9. Testing strategy

- **Unit**: `.desktop` parser, fuzzy-matcher, config loader, theme, protocol framing, notification size limits.
- **Integration** (headless compositor): run the compositor in a CI sandbox using the headless backend or a dedicated Xvfb, launch bar + launcher + daemon over the real shell socket, assert: hello/subscribe works; focus events reach the bar; launcher spawns a process and focuses the new window; notification card appears and clicks ack; config reload works. Golden-file snapshot tests for the bar/launcher rendered PNGs (rasterized into test buffers).
- **Fuzz**: IPC framing (`cargo-fuzz`), the notification forwarder, `.desktop` Exec parser.
- **CI**: `cargo clippy`, `cargo test`, `cargo fmt --check`, `cargo build` in release, `cargo audit`.

---

## 10. Risks and open questions

| Area | Risk | Mitigation |
|---|---|---|
| `.desktop` Exec parsing | Tricky quoting/expansion rules | Implement per spec exactly; add spec conformance test vectors; fuzz |
| `org.freedesktop.Notifications` v3 actions | Spec interactions | Keep spec coverage v1..v3; document edge cases; keep v4 as optional |
| Layer-shell input reliability | Exclusive-input fullscreen on wlroots | Mirror fuzzel's exact surface config; integration-test early |
| Text shaping performance | Not worth GPU here | CPU rasterization is enough; if slow, move to `cosmic-text` caching + measure before jumping to GPU |
| Bar vs. per-monitor bar | Design choice | Global bar first; per-monitor variant as a config switch |
| Launcher spawning vs. sandboxing | Any spawn is a potential shell escape | Strict spec-conformant `Exec`; no shell interpolation; `PATH` inheritance; no `%f` token on plain launch |

---

## 11. Recommended crates (defaults, all stable Rust)

- `wayland-client`, `wayland-server` (for any test compositor), `wayland-scanner` — protocol bits.
- `smithay-client-toolkit` (optional; consider if surface handling becomes repetitive; skipping it keeps dependencies smaller and lets you match the wlroots compositor exactly).
- `calloop` or `mio` + `polling` — main loop; `calloop` is the wlroots-idiomatic choice.
- `serde`, `serde_json`, `toml` — protocol + config.
- `tracing`, `tracing-subscriber`, `tracing-appender` — logs per component under `$XDG_STATE_HOME/myshell/logs/`.
- `tiny-skia`, `cosmic-text`, `font-db`, `image`, `resvg`, `jiff`, `clap`, `nix` (or `libc`), `zbus` (D-Bus), `nucleo-matcher`, `rayon` (one worker for SVG rasterization).
- `each_thread`? no. `signal-hook` for SIGHUP, `notify-rust`/`inotify-sys` for config watch.

---

## 12. Summary of what this buys

A shell that is: **small, robust, and separately restartable** (three independent processes), **protocol-standard** (layer-shell + `org.freedesktop.Notifications` + xdg-shell, not a bespoke compositor protocol), **composable** (the compositor is a minimal runtime; the shell is the product), and **testable** (unit + headless integration + fuzz). The system is built smallest-first: skeleton → compositor+bar → launcher → notifications → polish → packaging, with exit criteria per phase.

If you'd like, I can scaffold an actual `Cargo.toml` workspace + the `shell-protocol` frame codec + the bar's hello/subscribe pipeline as the concrete Phase 0/1 starting points once the workspace is available.

### Answer F

I have all the knowledge needed for this Wayland/wlroots design task. Writing the architecture plan now.

### Answer G

I only have read-only tools available, so I'll deliver the architecture plan directly here.

---

# Architecture Plan: Rust Wayland Desktop Shell (wlroots)

A desktop shell implemented in Rust composed of three cooperating processes — **status bar**, **launcher**, and **notification daemon** — built on top of a wlroots compositor.

## 1. Design Principles

- **Decoupled processes:** Each component is an independent Wayland client. Nothing is a single binary; this matches wlroots' philosophy (i3, sway, etc. are each their own process).
- **Seat-aware, one-shell-per-seat:** The shell attaches to the seat wlroots exposes. On multi-seat setups, the shell can be spawned per-seat (sway does this).
- **Protocol-over-monolith:** Prefer small, well-specified protocols (wlr-layer-shell, wlr-foreign-toplevel-management, xdg-shell, wlr-portal, zwp-ink-...) over private IPC where a protocol exists.
- **Async I/O core:** All networking/IPC and Wayland event loops live behind `async`/`tokio` (or an eventfd-driven `mio`) so a slow launcher or notification sink never blocks the bar's frame pump.
- **Config-driven, hot-reloaded:** Single TOML/YAML config; components watch it and re-render without restart.

## 2. Process Structure

```
┌─────────────────────────────────────────────────────────┐
│                   wlroots compositor (sway/i3-wl)        │
│   xdg-shell / wlr-layer-shell / wlr-portal / wlr-pipewire│
├─────────────────────────────────────────────────────────┤
│  ┌───────────────┐   ┌───────────────┐   ┌─────────────┐ │
│  │   Status bar  │   │   Launcher    │   │ Notification  │ │
│  │  (shell bar)  │   │  (menu/app)   │   │   daemon      │ │
│  └───────────────┘   └───────────────┘   └─────────────┘ │
│        │                   │                  │           │
│        └───── D-Bus / localhost socket ───────┘           │
│        (status bus)   (launch requests)   (notifications) │
├─────────────────────────────────────────────────────────┤
│                  shared libs (crates)                     │
│  wayland-shell · wlr-protocols · render · config · log   │
└─────────────────────────────────────────────────────────┘
```

### 2.1 Shared crate — `wayland-shell-common`
- Config model + loader (serde, with env overrides and hot-reload watcher).
- Logging setup (`tracing`), error types, PID/socket helpers.
- Shared D-Bus stubs for the notification + desktop-entry specs (avoid a hard `zbus` dependency for consumers that don't need it, or make it optional).

### 2.2 `wayland-shell-bar` (status bar)
- `wlr-layer-shell` **top layer**, `autohide` optional, configurable height/anchors/edges.
- Subsurfaces for segments; text via `cosmic-text` (fontconfig + system fonts).
- Subscribes to foreign-toplevel list to show window titles/icons per workspace/active.
- Tray via `wlr-system-tray` if available, else falls back to showing no tray.
- Renders on a timer + on state-change events (idle-inhibitor, waybar-style).

### 2.3 `wayland-shell-launcher`
- `wlr-layer-shell` overlay (or popup via `xdg-popup`) with a text entry.
- Completion + fuzzy match against `.desktop` files (parse `Exec=` after D-Bus/desktop-entry expansion).
- Launches via `execv`/`posix_spawn` semantics: build argv, fork+exec detached (double-fork, setsid, redirect fds) so the launcher doesn't outlive the shell.
- Optionally proxies `wlr-portal` `FileHandleImport`/`RunCommand` for privileged ops.

### 2.4 `wayland-shell-notifications`
- Implements **`org.freedesktop.DBus.Notification`** (`org.freedesktop.Notifications`): register, `GetServerInformation`, `Notify`, `CloseNotification`, `GetCapabilities`.
- Owns an **In-Memory Notification Storage** object with `GetNotifications`/`Add`/`Remove`/`Update` for newer clients.
- Emits a **local UNIX socket** (`notifyd.sock`) or D-Bus `org.freedesktop.Notifications` signal for the UI.
- Renders a popup list via `wlr-layer-shell` **overlay layer** (autohide, timeout per notification).

## 3. Protocols Used

| Component | Primary protocols |
|---|---|
| Bar | `xdg-shell` (base), `wlr-layer-shell-unstable-v1` (anchoring), `wlr-foreign-toplevel-management-unstable-v1` (window list), `wlr-system-tray-unstable-v1` (tray), `wlr-idle-unstable-v1` / idle inhibitor, `zwlr-output-management-v1` (monitors) |
| Launcher | `xdg-shell`, `wlr-layer-shell-unstable-v1` (or `xdg-popup`), `wlr-portal-unstable-v1` (RunCommand/privileged) |
| Notifications | `org.freedesktop.Notifications`, In-Memory Notification Storage, `xdg-desktop-portal` `Secret`/`FileHandleImport` (for payload handling), `wlr-layer-shell-unstable-v1` (popup) |
| All | `wlr-ink-unstable-v1` (input), `wlr-pipewire`/`wlr-screencast` (screenshots for launchers), `xdg-decoration-unstable-v1` (optional) |

Key design choice: **avoid re-implementing the window manager.** Foreign-toplevel-management gives read-only window/workspace state; the launcher never maps toplevels, it only requests actions.

## 4. Rendering

- **Headless-first rendering path:** Use `wlr-renderer` (via the compositor's exported renderer) is *not* available to a client. Instead, clients render into their own surfaces using **`wlr-layer-shell`** surfaces with the compositor supplying the renderer through `zwlr_export_layers`/`wlr_scene`? No — the correct approach:
  - Each client owns a `wl_surface` (or subsurfaces) and draws via **OpenGL (EGL)**, **Vulkan**, or **software (gbm/DRM)** depending on what the compositor advertises. The client queries the renderer type the compositor uses through `wlr_renderer_get_renderer`? 

Correction — the clean, correct model for a *client* shell:

1. **Client-side surface rendering.** The bar/launcher/notification popups are their own `xdg_toplevel` (bar: layer-shell surface) or layer-shell surfaces. They choose a graphics API:
   - **Preferred: OpenGL via `wgpu`** in native mode, or **`epoxy`/`winit`-provided EGL surface**.
   - **Fallback: software rendering** with `rpi`? Use **`wgpu` software backend** or `swr`/`llvmpipe` through EGL.
2. **Text/font** via `cosmic-text` + `fontconfig`; glyph atlas uploaded to GPU.
3. **Compositing of segments:** For the bar, build a small scene graph (a mini `wlr_scene`-like tree on the client) so animations (slide-in/out, crossfade) are cheap.
4. **Frame timing:** Drive redraws off `wl_surface.commit()` after a `vsync` — use the compositor's `wl_output` prepare/commit model (`zwlr_output...` not needed; `wl_output` gives `enter`/`leave`/`mode`/`scale`/`framerate`). Render on timer (e.g., 1 Hz for clock) + on-demand for events.
5. **HiDPI / scale:** Honor `wl_output` `scale` and `xdg-decoration`; render at `scale×` resolution, keep layout in logical px.
6. **Animation:** A small `tao`/`smithy`-style tweening loop; keep it off the Wayland event thread.

**Rendering constraint to respect:** A layer-shell client **cannot** draw over the login screen/lockscreen or privileged UI — the compositor clips the layer. Keep the launcher above-apps but below lockscreen (the compositor handles layer priority; use `overlay` layer and let the lockscreen layer win).

## 5. IPC Between Components

Three independent, minimal channels — no central daemon.

### 5.1 Status bus (bar ← compositor state)
- **Not** custom IPC. The bar gets state purely from **foreign-toplevel-management** (toplevel `title`/`app_id`/`state`/`output` events) and **idle** protocols. No extra socket needed.

### 5.2 Launcher ← notifications/other components
- **Local UNIX domain socket** (`@wayland-shell-notif.sock`) or a **D-Bus** private bus.
- The notification daemon exposes an endpoint the launcher (or a `waydialer`-style command line tool) can query for "last N notifications" or to open settings.
- Format: length-prefixed JSON or MessagePack over the socket; simplest is a newline-delimited JSON with a command tag.

### 5.3 External → Launcher (launch requests)
- **`xdg-open`-compatible CLI**: `wayland-shell-launcher exec <desktop-id|command> [args]`. Any app can shell out to this. Also expose a D-Bus `org.wayland.shell.Launch` interface.
- The launcher process must handle multiple concurrent connections (spawn a short-lived connection server, or accept once and loop).

### 5.4 Config propagation
- Config is **per-process file** (each component reads its slice of the shared TOML). A `wayland-shell-config watch` helper can send `SIGHUP` to running components so they reload. Alternatively a tiny broadcast socket; prefer signals for simplicity and correctness.

### 5.5 D-Bus
- The notification daemon is the only component that *must* speak real D-Bus (to satisfy clients). Implement a minimal **session bus** server: either talk to the user's session `dbus-daemon` (advertise via the `DBUS_SESSION_BUS_ADDRESS` env var passed by the compositor) or run a `zbus`-based private bus. Talking to the real session bus is strongly preferred for compatibility.

## 6. Build Order (incremental, testable milestones)

1. **M0 — Scaffold & common crate.** Cargo workspace, `wayland-shell-common` (config, logging, error types), CI skeleton, unit tests for config parsing.
2. **M1 — Headless Wayland connection test.** A tiny client that connects to `$WAYLAND_DISPLAY`, enumerates outputs, and prints seat/protocol capabilities. Proves the environment and the `wayland-client` bindings.
3. **M2 — Status bar (core).** Layer-shell bar + `cosmic-text` clock segment + foreign-toplevel title segment. Goal: a static, correct bar.
4. **M3 — Bar polish.** Anchors, autohide, multi-monitor, HiDPI scale, tray integration, animations.
5. **M4 — Notifications (backend).** D-Bus `org.freedesktop.Notifications` + In-Memory Storage over the real session bus; emit to the local socket. Unit-test the message handling with a fake bus.
6. **M5 — Launcher.** Layer-shell menu + `Exec=` desktop parsing + fork+exec launch + CLI + optional wlr-portal. Test that launching a `.desktop` spawns the right process.
7. **M6 — Notification UI.** Overlay-layer popup list, timeouts, click/destroy actions wired to the storage.
8. **M7 — Wiring & lifecycle.** A `wayland-shell` supervisor script that starts the three processes, sets `WAYLAND_DISPLAY`/`DBUS_SESSION_BUS_ADDRESS` for the launcher, sends `SIGHUP` for config reload, and handles seat/seat-replug.
9. **M8 — Robustness & polish.** Graceful handling of compositor restart, multi-seat, idle-inhibitor, Waybar/systray edge cases; integration tests against a real sway/i3-wl instance in CI.
10. **M9 — Documentation.** README per crate, config reference, protocol compatibility matrix, troubleshooting for lockscreen layering and session-bus availability.

## 7. Recommended Rust Crates

- `wayland-client` (+ generated `wlr-layer-shell-unstable-v1`, `wlr-foreign-toplevel-management-unstable-v1`, `wlr-system-tray-unstable-v1`, `wlr-idle`, `wlr-ink`, `wlr-pipewire`, `xdg-desktop-portal` protocol crates)
- `wgpu` (rendering) or `epoxy`/`glutin` (GL) with `cosmic-text` (fonts)
- `zbus` (D-Bus for the notification daemon) — optional feature
- `tokio` or `mio` (event loop / socket I/O)
- `serde` + `toml`/`serde_yaml` (config)
- `tracing` (logging), `anyhow`/`thiserror` (errors)
- `clap` (CLI), `notify` (config file watching)

## 8. Key Risks & Mitigations

- **Rendering API availability:** compositor may only offer GL or only software. → Abstract the renderer behind a trait; try `wgpu` backends in order, fall back to software.
- **Session D-Bus presence:** some wlroots setups don't start a session bus. → Notification daemon must work standalone over its local socket and degrade gracefully; only expose D-Bus when `DBUS_SESSION_BUS_ADDRESS` is set.
- **Lockscreen layer priority:** launcher/popups can't draw over a lockscreen. → Use `overlay` layer and detect/defer to the lockscreen surface; don't try to out-draw it.
- **Multi-seat:** shell must bind to the correct `wl_seat`. → Enumerate seats; consider per-seat instances.
- **Fork/exec safety:** launching must detach cleanly and not leak fds to the compositor/other components. → Double-fork, `setsid`, close inherited fds, use `posix_spawn` or careful `std::process::Command::spawn`.

This gives you a testable, incremental build where each milestone is independently runnable and verifiable in a real wlroots compositor.

### Answer H

Here's the full architecture plan. Since the work directory is empty and this harness has no file-write tool, the plan is delivered inline — it's written to drop straight into `docs/architecture.md` in a real checkout.

---

# Rust Wayland Desktop Shell — Architecture Plan

A note on names: `ws-*` binaries are placeholders; rename to your product before shipping. The plan targets a wlroots-based compositor, with the shell split into separate processes (the Sway/Hyprland model) rather than an in-process shell like GNOME Shell. That choice drives everything below.

## 1. Goals & non-goals

**Goals**
- Status bar, launcher, and notification daemon as separate OS processes, all Wayland clients of the same compositor.
- Clean crash isolation (a misbehaving module can't take the compositor down).
- Standard external contracts (freedesktop notifications spec, session D-Bus, XDG desktop menus, logind) so existing apps work unmodified.
- Config-driven theming and workspaces; multi-monitor from the start.

**Non-goals / out of scope (for v1)**
- Screen-locking (`ext-session-lock-v1`) and controlled app spawning/sandboxing — note as v2.
- Full `wlr` xdg-activation focus arbitration beyond basic notifications activation.
- Screen-cast/screen-copy — optional later.

## 2. The shell at a glance

```
                    session supervisor (ws-session)
                    ├── ws-compositor ── wlroots ── outputs / input / windows
                    │       │
                    │    unix socket  (events →)
                    ▼       │
                  ws-broker ── JSON/CBOR over $XDG_RUNTIME_DIR/ws/broker.sock
                    │  ▲                                 ▲
            subscribe│  │ requests             subscribe  │ requests
                    ▼  │                                 ▼
              ws-bar      ws-launcher            ws-notifier
        (per-output) (overlay, all outputs)   (top-right stack)
                    │
            session D-Bus: org.freedesktop.Notifications (owned by
            ws-notifier), logind, PulseAudio-ish, MPRIS, NM
```

Each component is a resident process. Crashed components are restarted by the session supervisor with backoff; the compositor and the session supervisor are the only processes that get "restart or exit" semantics.

## 3. Process structure

| Process | Role | Spawn/Restart semantics |
|---|---|---|
| `ws-session` | Parent/supervisor: spawns everything in the right order, reaps children, restarts crashed children with backoff, cleans up on exit. Not a shell ui. | Singleton; exits cleanly when the compositor exits (session end). |
| `ws-compositor` | wlroots/C-backed Wayland compositor (Rust FFI): outputs, input (seats, xkbcommon keymaps), xdg-shell for app windows, layer-shell server-side, workspaces, focus, keybindings, cursor, config load, output hotplug. | Singleton; session end = exit. |
| `ws-broker` | State service. Single source of truth for: focus/window registry, workspace state (per output), active-window info, system metrics (battery/network/volume/media), UI triggers. Owned by broker, served to all clients. Subscribe-and-push + request/reply. | Restart on crash (clients reconnect; state re-synced from compositor). |
| `ws-bar` | Layer-shell client. One instance renders per-output sub-surfaces (clock, workspace indicator, active-window title, volume/battery/network, menu/app launcher button). Renders on change + 1Hz tick, not vsync-flood. | Restartable independently of other clients. |
| `ws-launcher` | Layer-shell overlay. Resident process; opens/closes via broker trigger + hotkey. Fuzzy search over XDG applications + window list + system actions. Keyboard/pointer exclusive while open. | Restartable independently. |
| `ws-notifier` | Implements `org.freedesktop.Notifications` over session D-Bus (via `zbus`) + layer-shell surface rendering the notification stack. Queues, renders, expires, and emits `ActionInvoked`/`NotificationClosed` D-Bus signals. | Restartable independently (D-Bus name re-registered on boot). |

**Why a broker instead of direct compositor→client sockets?**
- One writer (the compositor) turns window/focus events into one typed event stream; every client subscribing would otherwise receive the same events over N sockets.
- Clients never parse focus/window data from raw wlroots-adjacent formats — they get a stable `ws-protocol` schema.
- A client that restarts can re-sync from the broker instead of needing compositor special-casing.
- Cost: one extra process + one extra hop for request/reply. Accepted; the latency budget (single-digit ms) is met with a Unix socket + serde.

**Why out-of-process shell rather than in-compositor?**
- Crash isolation: a bug in the launcher or the bar doesn't kill the compositor or other components.
- Themes and modules can be added/removed by replacing one small process without touching wlroots.
- Enables a future rewrite of one component (e.g., the launcher) in a different stack without touching the compositor.

### 3.1 Session runner

`ws-session` does not need to be a big init system. It:
1. Reads `$XDG_CONFIG_HOME/ws/config.toml` (defaults).
2. Creates `$XDG_RUNTIME_DIR/ws/` (mode 0700).
3. Spawns `ws-compositor` first (it must exist before shell clients can query it), waits for a "ready" acknowledgment over a dedicated socket.
4. Spawns `ws-broker`, waits for broker readiness, then spawns `ws-bar`, `ws-launcher`, `ws-notifier`.
5. Monitors children. On crash, respawn with exponential backoff (cap ~5 restarts in 10 s); on compositor or broker exit with loss, exit the session.
6. Handles `SIGHUP` = reload config/hot-reload (compositor already handles its own SIGHUP; supervisor passes it).

Rationale: a thin supervisor using `tokio::process::Command` + child reaper is ~200 lines; doing it in the compositor or in a bash script would entangle it with lifecycle logic and is harder to test.

## 4. Protocols

Three protocol layers, distinct by audience:

### 4.1 Wayland protocols (client side, per shell component)

| Protocol | Used by | Notes |
|---|---|---|
| `zwlr_layer_shell_v1` | bar, launcher, notifier | Versioned server-side support (v1–v4). Anchors: `top`/`bottom` for bar, fullscreen for launcher, `top` + right anchor for notifications. Layers: bar `top` (or `background`/`overlay` per config — default `top`), launcher `overlay`, notifications `top`. `keyboard_interactivity`: bar `none`, launcher `exclusive` while open / `none` when closed, notifications `none`. `exclusive_zone`: bar = its height (so windows don't sit under it), launcher = 0, notifications = 0. |
| `text-input-v3` (`zwp_text_input_v3`) | launcher | Text editing: cursor shape, composition, keyboard layout. Handled via `wayland-client` (or a small wrapper); no sctk text-input module is assumed. |
| `wl_shm` (v1, client) | all surfaces | Simplest robust path. Upgrade bar/launcher to `zwp_linux_dmabuf_v1` later for zero-copy, especially for the full-screen launcher. |
| `wl_surface`, `wl_region`, `wl_buffer`, `wl_output` | all | Standard. Region for partially transparent overlays. |

Launcher text input, bar, and notifications **do not** use `xdg-shell` — layer shell is the right abstraction (no focus, no decoration, no separate toplevel lifecycle) and matches sway/hyprland. App windows are handled by the compositor via `xdg-shell` v6 (server-side).

### 4.2 Wayland protocols (compositor side, server-side with wlroots)

| Protocol | Support | Purpose |
|---|---|---|
| `xdg-shell` v6 | wlroots (`wlr_xdg_shell`) | App windows (full-screen, tiled, fullscreen-state). Not used by shell components. |
| `zwlr_layer_shell_v1` | wlroots (`wlr_layer_shell_v1_surface`) | Server-side layer surfaces; bar/launcher/notification stack. |
| `wl_seat`, `wl_keyboard`, `wl_pointer`, `wl_touch`, `wl_output` | wlroots (`wlr_input`, seat) | Physical/virtual input, keymaps, cursor. |
| `zwp_keyboard_shortcuts_inhibit_v1`? optional | optional | Optional: shell can inhibit app shortcuts when launcher is open. |

### 4.3 D-Bus contracts (external audience, session bus + system bus)

| Contract | Owning component | Used by | Notes |
|---|---|---|---|
| `org.freedesktop.Notifications` | `ws-notifier` | all apps | Standard spec. `Notify(...) → id`. Events: `NotificationClosed(id, reason)`, `ActionInvoked(id, action)`. |
| `org.freedesktop.login1` (or `org.systemd.Login1`) | `ws-broker` (via requests) | `ws-launcher` | Suspend/reboot/shutdown for power actions; requires polkit (default). Surface as "unsupported until polkit wired" in v1 docs. |
| `org.pulseaudio.Server` (or PipeWire-compatible Pulse API) | `ws-broker` | `ws-bar`, `ws-launcher` | Volume/mute, sink change. Session bus. |
| `org.mpris.MediaPlayer2.*` | `ws-broker` | `ws-bar`, `ws-launcher` | Media state (play/pause/next/prev) + track. Session bus via `org.freedesktop.DBus.Properties` + `org.mpris.MediaPlayer2.Player`. |
| NetworkManager (`org.freedesktop.NetworkManager`) | `ws-broker` | `ws-bar` | Network state. **System** bus (zbus). Read-only query of `Wireless`/`Connections`/`State`. |
| Battery / thermal | `ws-broker` | `ws-bar` | sysfs (`/sys/class/power_supply/*`) or the `sysinfo` crate — no D-Bus required. |

Note: the compositor does **not** participate in D-Bus. It talks to the broker over a private socket (4.4). This keeps compositor lifecycles clean and prevents the bar/launcher from being D-Bus-exposed.

### 4.4 Internal IPC

See section 5.

## 5. IPC between components

### 5.1 Broker protocol (Unix socket, JSON frames)

**Transport:** `$XDG_RUNTIME_DIR/ws/broker.sock` (mode 0600), newline-length-prefixed frames, serde + serde_json, over `tokio`. Why JSON over a binary format (CBOR/bincode): debuggability (`cat`/`jq`), human-readable event dumps, negligible size for a desktop shell (low event rate, high ceiling). If profiling ever demands it, a CBOR `serde_transmute` swap requires no protocol-shape changes — the schema is the stable part, not the wire format.

**Frame:**
```json
{
  "version": 1,
  "kind": "event",        // "event" | "request" | "response"
  "id": "uuid",           // for request/reply correlation
  "channel": "focus",      // subscribable channel
  "payload": { adjust by payload rules below }
}
```

**Channels (subscription-push):**

| Channel | Payload |
|---|---|
| `focus` | `{ window_id, app_id, title, workspace: u32, output_id: u32 }` |
| `windows` | `{ window_id, title, app_id, output_id, fullscreen, inhibited }` (full list by default, with incremental updates) |
| `workspaces` | `{ monitor_id, active, available: [u32] }` |
| `outputs` | `{ output_id, connector, width, height, scale, focused, modes: [w,h,scale] }` |
| `metrics` | `{ battery_pct, battery_state, volume, muted, network_state, media: ?{title, artist, playback_state, can_pause} }` |
| `ui` | `{ open_launcher }` (also: `close_launcher`, `show_notifications`) |

**Requests (request/reply):**
- `get_state(focus|windows|workspaces|outputs|metrics)` → current snapshot
- `set_workspace(workspace_id, focus_app_id?)`
- `focus_window(window_id)` / `focus_app(app_id)`
- `spawn(argv, cwd?, env?)` — **validated**: argv as `Vec<String>`, no shell-string parsing, cwd must be a real dir, applications spawned through validated `.desktop` entries only (XDG menu parsing, see 7.3).
- `reload_config` — push a config reload downstream.
- `open_launcher_request` / `close_launcher_request`

**Subscription rules:**
- Each client opens one socket per component process.
- A client subscribes to channels it wants (bar: `focus`, `workspaces`, `outputs`, `metrics`; launcher: `windows`, `focus`, `workspaces`, `outputs`, `ui`; notifier: `outputs`, `ui` for trigger control).
- The broker also accepts "snapshot" requests on connect so a reconnecting client re-syncs without waiting for the next event.

**Compositor → broker:** the broker subscribes to the compositor events on a separate connection (the broker initiates, which is cleaner than compositor connecting out — compositor stays dumb). Compositor sends a one-shot `ready` handshake; broker then maintains the subscription. If the broker dies, the compositor reconnects on its configured retry interval.

**Why not `sdbus`/dbus for internal IPC:** D-Bus is the external contract; internal IPC is a hot path where latency matters and the wire protocol changes rarely. Unix socket + serde + tokio is trivially cheap to run on the same user.

### 5.2 Components → compositor
None. Shell components must **never** write to Wayland surfaces the compositor doesn't own. All decisions (focus, workspace, output changes) flow: compositor → broker → shell clients.

### 5.3 Components ↔ D-Bus
Components talk D-Bus directly where the contract is external (`ws-notifier` owns the notifications spec; `ws-broker` serves metrics via zbus). They don't proxy D-Bus through the broker; the broker owns *metrics* and the *window/focus registry*, while the bar consumes those independently.

## 6. Rendering pipeline

All shell surfaces follow the same render path, differing only in surface geometry and content:

**Stack:** `wgpu` (GPU) primary; `tiny-skia` software fallback via the `ws-shared` crate behind a `render-mode` feature. Consumers: `zbus`/`tokio`/`serde`/`tracing` are not rendering-relevant.

**`ws-shared` crate** (`crates/ws-shared`) provides:
- Text: `fontdb` (discovery) + `cosmic-text` (shaping, layout, rasterization) — deterministic, crisp, works with fonts from system `/usr/share/fonts` and user dirs. Cache shaped glyphs per (text, size, fallback) tuple.
- Icons: `resvg` (SVG, for icon-theme) + native PNG decode. Cache by resolution; prefetch at startup. Skip Cairo/Ghostscript; SVG via resvg is fast and small.
- Colors: module `Layout` (padding, gaps), `ColorScheme` (TOML-driven), `RoundedRect` (fragment shader / visual mask), and a `Surface` abstraction over `wl_surface` + wgpu swapchain.

**Surfaces:**
- Surfaces render into `$XDG_RUNTIME_DIR` caches; no windows on the filesystem.
- Per-output surfaces: the bar renders per output; the launcher renders over the focused output; the notification stack renders over the focused output (right edge, below top bar).
- Render discipline: draw on `viewport`-side requests from the broker only — not on every vsync. The launcher and notifier animate (fade, slide) on an internal 60 Hz timer only when animating; otherwise fully idle.
- Bar re-renders on: broker events (focus, workspace, metric, output change) and 1 Hz tick (clock). No vsync floods.
- Rounded corners, subtle shadow, and 0.2–0.4 alpha background for the launcher overlay — pure fragment shader, no extra pass.

**Fonts & icons:**
- `cosmic-text` for text (including fallback chains — it handles glyph fallback between fonts automatically; verify that means covered at implementation time).
- `fontdb` to discover system fonts; add the user's font dirs from `$XDG_DATA_HOME/fonts`.
- Icons: apply the system icon theme via `/usr/share/icons/<theme>/...`; lazy-load.

**shm vs dmabuf:**
- v1: `wl_shm` for all surfaces — works everywhere, simplest, matches wlroots default (`wlroots`' `pixman` renderer is well-tested). Widths are small (bar ~40 px; launcher ~600 px; notifications ~400 px) — shm fine.
- Later upgrade: launcher (fullscreen) to `zwp_linux_dmabuf_v1`. Bar and notifier can stay shm; not perf-critical to move them.

## 7. Components

### 7.1 `ws-compositor`

**Responsibilities (wlroots):**
- `libseat` + DRM/KMS output driver (`wlroots` `wlr_backend_headless` for CI/headless tests).
- `wlroots` renderer: `pixman` for v1 (robust, universal); `Vulkan` renderer option later for effects.
- Output management: hotplug, `wlr_output` damage, scaling, mode management.
- Input: `wl_seat` emulation via libseat, `xkbcommon` keymap handling (layout from `$XDG_CONFIG_HOME/kbd/default.keymap` — configurable via config.toml), repeat handling, pointer cursor.
- Server-side `zwlr_layer_shell_v1`; server-side `xdg-shell` v6 (full client support).
- Window management (v1): a simple **workspace + focused window** model, not a tiling layout engine. Window behavior:
  - `Super+1..9`: switch workspace (per output).
  - `Super+Shift+1..9`: move focused window to workspace.
  - `Super+Tab`: cycle windows in workspace; `Super+L`: (optional) lock screen stub.
  - `Super+` launcher trigger: `Shortcut(launcher.show)` — sent through broker.
  - `Focus`: follows pointer and keyboard focus over windows, with layer-shell keyboard interactivity for the launcher.
- Keybinding config via `config.toml` `[keybindings]`.
- `xdg-shell` not used by shell components.

**Not in v1:** tiling/master-stack layout engine (that's a later decision; the broker's window registry can later host a `layout` concept without changing clients).

**Build:** `ws-compositor` is a Rust crate that builds/links the wlroots C library. Two options:
- **(Chosen) `bindgen` over system wlroots** — pin wlroots version (e.g., 0.17.x; verify current wlroots version at implementation time), build `build.rs` generates bindings, or use maintained `wlroots-rs` FFI crate if it's stable. Risks: API drift; flag in CI.
- **(Alternative) `smithay`** — pure-Rust compositor lib used by Niri/COSMIC. Stronger Rust ergonomics, but it's *not wlroots*; if the user wants to trade "wlroots" for ergonomics, the broker/component plan survives almost unchanged. State this explicitly.

**FFI hygiene:** wlroots `C` objects must be wrapped in Rust types with correct ownership semantics (`wlr_output` → `Output`, `wlr_xcursor_manager` → `CursorManager`, etc.). Keep the FFI layer minimal: one small module `ffi.rs` exposing the needed subset of wlroots calls.

### 7.2 `ws-broker`

**Owns:**
- `window registry` — all windows: id, title, app_id, output, fullscreen, position/size/workspace.
- `focus` — current focused window + focused workspace.
- `workspaces` — per-output list + active.
- `metrics` — battery, volume/muted, network, media state (via D-Bus), clock (1 Hz).
- `outputs` — full list + focused output.

**Source of truth for windows/focus:** broker subscribes to compositor events on the session runner-spawned socket. On `ready`, compositor sends initial snapshot; broker keeps the latest.

**Metrics ingestion:**
- Battery: read `/sys/class/power_supply/BAT*/charge_full`, `/sys/class/power_supply/AC/online` etc. via `sysinfo::System` and sysfs — refresh every 5s.
- Network: NM D-Bus on the **system bus** via `zbus::Connection` (read-only), plus `nm-online` fallback; refresh every 10s.
- Volume/mute: PulseAudio-compatible `org.pulseaudio.Server` on the **session bus** — `get_volume`, `get_mute` — refresh on change (via `GetAllVolume` notification?) or simple 2s poll.
- Media: `org.mpris.MediaPlayer2.Player` (via `org.freedesktop.DBus.Properties`) — subscribe to `PropertiesChanged` for updates. No poll.

**Broker restart semantics:** on crash, broker restarts empty; it reconnects the compositor subscription first (events come back), then clients reconnect and re-sync via `get_state`. Document this to users as "briefly broken panels on broker restart, recovers automatically".

**Not in v1:** a polling/watchdog loop for XDG menu apps (launcher renders app lists directly; broker serves only the `spawn` action after validation).

### 7.3 `ws-launcher`

**Layout:** centered overlay, ~720 px × max-height, 1-line fuzzy search input at the top (15–18 px font), list of entries below (icon, title, description), grouped by section: Apps (alphabetical match), Windows (current session), System (suspend/reboot/shutdown/lock — shown at the bottom).

**Launcher open/close:**
- Trigger: broker `ui` channel `open_launcher` (from compositor keybinding). `close_launcher` closes it.
- Trigger from CLI? Not in v1.
- When closed: surface commits with empty region (invisible) and `keyboard_interactivity=none`; windows below remain interactive. Resident process.
- While open: `keyboard_interactivity=exclusive` (captures keyboard), full-screen layer with alpha background covering the focused output. Pointer events are captured to the surface itself — single full-screen surface, not multiple sub-surfaces.

**Window-opening:** click or `Enter` → broker `focus_window(id)`.

**App spawn (validated):**
- XDG menu dirs parsed on every open (cached, 5s staleness).
- Each entry: `.desktop` file → `Exec=` field → split on whitespace **only after stripping field codes** (`%f`, `%u`, `%U` — no shell).
- Apps with `Kiosk=true`? — handled via standard rules (skip terminal normalization); window should be focused on launch (via broker).
- `spawn()` request to broker validates `argv` non-empty, `cwd` is real path, and the app id matches the chosen `.desktop` entry.

**Fuzzy matching:** `nucleo` or `skim` (either is fine; both are mature, no C bindings). Ranked scoring: exact substring > prefix > fuzzy match > initialism.

**Text input:** `text-input-v3`. Cursor handling: store the cursor position from configure events (v3 exposes cursor location via `zwp_text_input_v3.set_cursor_pos`), draw a filled rectangle. No IME in v1; documented as v2.

### 7.4 `ws-bar`

**Per-output sub-surfaces** (one client, N output sub-surfaces). Surface geometry: full-width, 30–40 px tall, top (or bottom, configurable).

**Modules:**
- Left: workspace indicator (squares for each workspace, active highlighted; click → `set_workspace`).
- Center: active window title + app icon (optional).
- Right:
  - Clock (1 Hz tick, `%H:%M %d %b`).
  - Battery (%, charging icon/level).
  - Volume (mute icon + %; click → cycle or right-click → volume control placeholder).
  - Network (icon for connected/disconnected/tethered).
  - Media (icon + title — optional).
  - Menu button (click → open launcher via broker `open_launcher`, or a minimal "menu" surface; v1: same as hotkey).

**Render discipline:** dirty-flag driven. Subscribe to `focus`/`workspaces`/`outputs`/`metrics`; render only on events + 1 Hz tick. State machine: `Idle → Dirty → Rendered`.

**Font rendering** for the clock/labels: `cosmic-text` (font-group: system UI font), size 13–14 px. Icons: `resvg` SVG cache (battery, wifi, volume `/usr/share/icons/...` — pick from the system icon theme).

### 7.5 `ws-notifier`

**Spec contract (`org.freedesktop.Notifications`):**
- Implements `Notify(app_name, replaces_id, app_icon, summary, body, actions, hints, expire_timeout) → uint32 id`.
- Emits `ActionInvoked(id, action_key)` and `NotificationClosed(id, reason)` on the session bus for the caller.
- `replaces_id` — same app/header pair closes the old notification and emits `ActionInvoked`? Standard behavior: replaces by id.
- Expiry: per `expire_timeout` (default 5000 ms if -1). When the queue reaches 5 active notifications, oldest is auto-expired.

**Rendering:** stack on the focused output, top-right, one surface per notification (independent rounded rects + drop shadow). Animations: fade in/out 150 ms, slide from top.

**Activation:** clicking a notification (or its action) → broker `focus_window(window_id)` if the notification carries a matching window, or simply notify the app via the D-Bus signal `Activated` (spec: the app doesn't need broker — the daemon emits the signal to the caller). Simpler: emit `Activated(id)` signal + optionally focus via broker. Keep both paths; start with signal-only.

**Actions:** `Close` (always), per-notification hint-defined actions (e.g., reply — not v1).

**D-Bus impl:** zbus with standard spec. No sandboxing needed.

### 7.6 `ws-session`

Covered in section 3.1.

## 8. Key bindings & UI triggers

| Trigger | Action |
|---|---|
| `Super+Space` (configurable) | `ws-compositor` → broker `ui.open_launcher` → `ws-launcher` opens. While open: `Super+Escape` → `close_launcher`. |
| `Super+1..9` | Workspace switch |
| `Super+Shift+1..9` | Move focused window |
| `Super+Tab` | Cycle windows in workspace |
| `Super+Shift+F` | Toggle fullscreen (focused window) |
| `Super+Ctrl+L` | (Optional) lock stub — placeholder for future `ext-session-lock-v1` |
| Launcher: `Ctrl+N` | Close launcher |
| Notifier: click close | Dismiss |

## 9. Config & theming

**TOML config** at `$XDG_CONFIG_HOME/ws/config.toml` (defaults documented in-code):
```toml
[shell]
name = "ws"
[compositor]
outputs = "auto"          # auto = hotplug; output list optional
keybindings = { show_launcher = "Super+Space" }
[bar]
position = "top"          # "top" | "bottom"
height = 32
[launcher]
width = 600
position = "center"       # centered overlay; or "top- center"
[notifications]
max_stack = 5
timeout = 5000
[theme]
bg = "#1e1e2e"
fg = "#cdd6f4"
accent = "#cba6f7"
```

Themes: a `ws-shared` `Theme` struct — TOML-backed (in-code defaults + user overrides). Global and per-component overrides allowed later.

## 10. Failure modes, recovery, and observability

| Failure | Recovery |
|---|---|
| Component crash | Broker/supervisor restart; clients re-sync (broker retains state). Compositor retains state in-memory. |
| Broker restarts | Compositor drops broker subscription; reconnects. Clients get broker restart notification; they re-sync on reconnect. |
| Compositor restart | Session supervisor respawns compositor; shell components get disconnected (they're Wayland clients — their surfaces are destroyed and reconnect on restart). |
| D-Bus bus loss (session bus down) | D-Bus callers see an error; notifier degrades to no-notifications until bus returns. |
| Theme/font resolution failure | Fallback glyph rendering, `ehu` placeholder — user sees square, not crash. |
| wlroots/Vulkan rendering failure | Compositor starts `pixman` (slow, correct) — configuration-driven, not auto-failover. |

**Observability:** `tracing` with env-var filter (`RUST_LOG=ws=info`); each component logs to stdout; session supervisor redirects to `$XDG_RUNTIME_DIR/ws/logs/<component>.log`. `ws-compositor` keeps a `stats` unix socket? — out of scope.

## 11. Build system & CI

- **Rust workspace** (`Cargo.toml`): member crates `ws-protocol`, `ws-shared`, `ws-compositor`, `ws-broker`, `ws-bar`, `ws-launcher`, `ws-notifier`, `ws-session`. Shared deps: `tokio`, `serde`/`serde_json`, `tracing`, `zbus`, `wayland-client`/`wayland-backend`.
- **wlroots**: pin to a known wlroots release; build via meson (vendored in `vendor/wlroots`) or system package with `pkg-config`. Bindings: `bindgen` in `build.rs`.
- **Tests:**
  - Unit: `ws-protocol` serde round-trip, broker state machine, font/layout modules.
  - Integration: headless wlroots backend — spawn `ws-compositor` with `--headless`, fake wl_shm surface rendered by a stub client, verify event fan-out to bar/broker/notifications. `ws-launcher` app-menu parser tests with a synthetic XDG application dir.
  - Protocol-compliance: `dbus-send`-based integration test for notifications spec (`Notify` → `ActionInvoked` → `NotificationClosed`).
- **CI** (GitHub Actions or similar): cargo test on headless backend, clippy/fmt.

## 12. Build order (phases)

| Phase | Deliverable | Acceptance | Notes |
|---|---|---|---|
| 0 | Workspace skeleton + rust-toolchain + CI + basic README | Workspace builds; `cargo test` green on empty crates | — |
| 1 | `ws-compositor` core: libseat + DRM/KMS + `wlr_shm` + xdg-shell v6 + pixman renderer | App windows (e.g., `kitty`, `foot`) open fullscreen; move/focus/resize; `Super+1..9` workspace switch (window layout impl); headless backend tested | Single focus model (no layout engine) |
| 2 | `ws-protocol` + `ws-broker` + wire to compositor | Broker receives + re-broadcasts focus/window events; bar subscribes and logs "Hello, window X" on focus change | Mock client + `cat $XDG_RUNTIME_DIR/ws/broker.sock` debug tools |
| 3 | `ws-bar` skeleton: per-output layer-shell surface, `wl_shm`, clock + workspace indicator, wgpu render path | Bar renders; clock ticks at 1 Hz; workspace indicator tracks workspace switches; click to switch | wgpu primary, shm surfaces — check perf |
| 4 | `ws-launcher` core | Opens/closes on `Super+Space`; input text; apps list renders (XDG menu parsing); click/Enter launches app; Escape closes | Fuzzy matcher integrated; validated argv |
| 5 | `ws-notifier` + D-Bus | `org.freedesktop.Notifications.Notify` works; stack renders; expires on timeout; `ActionInvoked`/`NotificationClosed` emitted | Test client via `dbus-send`; signal-based activation |
| 6 | `ws-launcher` windows + system actions | Window list in launcher; click to focus; System actions (suspend via logind, with polkit) | — |
| 7 | `ws-bar` metrics modules | Battery/network/volume/media displayed and updated via broker | sysinfo/sysfs for battery; NM/pulse D-Bus |
| 8 | `ws-session` supervisor + config rewrite | Full session boots; component crash → restart; compositor exit → session exits | `ws-session` log + config reload |
| 9 | `ws-session` theme system + notifications/launch/bar polish | Rounded corners, alpha backgrounds, icons, fallbacks; theming TOML support | — |
| 10 | Output/hotplug finalization + multi-workspace + dmabuf upgrade | Full-screen launcher, multi-output bar, dmabuf for launcher | — |

**Why this order:**
- Compositor first (Phase 1) — it's the load-bearing dependency.
- Broker before any clients (Phase 2) — otherwise components duplicate state and re-derive focus events.
- Bar before launcher before notifications (3,4,5) — smallest visual wins first; launcher and notifications can develop in parallel under the same broker.
- Metrics after visuals (Phase 7) — easier to test real rendering once the shell boots end-to-end.
- Supervisor (Phase 8) comes late because it depends on all components being stable enough to register/respawn.
- D-Bus notifications in Phase 5 — it's an external contract; earlier discovery of spec differences saves rework.

Stopping rule per phase: the phase's acceptance criterion must pass in CI before moving on; don't start Phase N+1 until Phase N is green.

## 13. Security & privacy notes

- Broker socket: `$XDG_RUNTIME_DIR/ws/broker.sock`, mode `0600`, user-only (systemd-nspawn-style isolation). Broker does not bind network interfaces.
- Broker `spawn()` validates: `argv` contains no shell metacharacters — passes an explicit argv, cwd is a directory, app must be registered from a validated `.desktop` entry. No `sh -c`.
- Notification daemon is D-Bus-exposed; it does not leak window titles beyond what it has (it doesn't know titles at all).
- Compositor handles focus/pointer/input — single point of "trusted" code. Components are rendered surfaces + state readers.
- App titles/app-ids shown in bar/launcher are exposed to processes in the same user (accepted for a desktop shell).

## 14. Risks & open questions

| Risk | Mitigation |
|---|---|
| wlroots API drift | Pin wlroots; CI pin version; bindgen at build time. |
| wgpu/compositor-surface lifecycle | Verify layer-shell + wgpu 0.30+ render loop on real hardware (one full swap-chain at a time, fully synchronous present). Fall back to `pixman` path for launcher if wgpu hits driver issues — desktop shell must work on old GPUs. |
| wlroots bindgen quality | Wrap in `ffi.rs` with documented ownership semantics; keep FFI usage narrow. |
| `cosmic-text` feature-complete? | Validate fallback-glyph handling on CI boxes; if missing, fallback to `glyphon`? or `tiny-skia` text with a font-fallback path; measure. |
| Layer shell v4-only features | Handle version negotiation; operate on v1–v3 universally, prefer v4 gracefully if available. |
| Session supervisor complexity | Keep it ~200 lines; resist adding it a personality. |
| Theme/icon-theme discovery | Fallback: system default icon theme + `places`. |

## 15. Appendix: crate selections

| Concern | Crate(s) | Notes |
|---|---|---|
| Runtime | `tokio` | Single-threaded-ish; pinned |
| Window/surface protocol | `wayland-client`, `wayland-backend`, `smithay-client-toolkit` (optional) | Layer-shell + `wl_shm` + `text-input-v3` |
| Compositor | wlroots (vendored or system) + `bindgen` | Binding code in `ffi.rs` |
| Clients (render) | `wgpu`, `tiny-skia` (fallback), `cosmic-text`, `fontdb`, `resvg` | Rounded corners + SDF via fragment shader |
| Fuzzy matching | `nucleo` (or `skim`) | Either; test on real workloads |
| Config | `serde`/`toml` | TOML only in v1 |
| IPC | `serde`/`serde_json` | JSON on Unix socket |
| D-Bus | `zbus` | Notifications + metrics + logind |
| Logging | `tracing` + `tracing-subscriber` | Env filter |
| State machine | custom (`ws-protocol` serde) | ~50 lines, no crate needed |
| Supervisor/reaper | `tokio::process::Command` | No systemd dependency for v1 |
| System metrics | `sysinfo`, sysfs, `zbus` (NM/pulse) | — |
| CLI (optional) | `clap` | For `ws-session --headless` |

---

## Decision summary

| Decision | Choice | Why |
|---|---|---|
| Shell as separate processes | Out-of-process shell | Crash isolation, independent lifecycle, reusable |
| Single source of state | `ws-broker` | One writer (compositor), all clients sync |
| Text rendering | wgpu + cosmic-text | Crisp, hardware-accelerated, reasonable text path |
| Notification ownership | `ws-notifier` D-Bus service | Standard spec contract |
| Layer shell | `zwlr_layer_shell_v1` | No toplevel lifecycles, standard for overlays |
| Wayland vs D-Bus for shell IPC | Unix socket (internal), D-Bus (external) | Hot path + debuggability vs. external contracts |
| Compositor-side protocol | wlroots `xdg-shell` + `layer-shell` | Existing focus/window model, no custom protocol |
| v1 no tiling | Single-window-per-workspace model | Lets shell components ship first; tiling is separable |

**Immediately to consider:** the user should confirm (a) that the `smithay`-vs-wlroots trade-off is intentional, (b) that the launcher text-input path via `text-input-v3` is the intended approach vs. something simpler, and (c) whether notifications should also use `zwlr_layer_shell_v1` surfaces or prefer xdg_toplevel windows if wlroots' layer-shell server-side support proves incomplete.

---

### What I deliberately did not do

- I did not create any source files (no `write` tool in this environment, and architecture plans shouldn't be built yet).
- I did not claim v1 "done" — this is a plan, and the doc says where the engineering risk lives.
- I did not invent unreleased wlroots API names; anything version-sensitive (wlroots version, concrete bindgen story, `cosmic-text` fallback coverage) is flagged as "verify at implementation time".

If you want, I can next: (a) produce a parallel checklist of the `ws-protocol` JSON schema (per channel), (b) a phase-by-phase PR breakdown (Phase 1 → Phase 10 with acceptance criteria already drafted above), or (c) a worktree sketch with the Cargo workspace layout + meson/wlroots submodule layout.

### Answer I

All exploration is exhausted; the Pi harness docs are confirmed irrelevant. This is a pure design task. Note: this harness exposes only read/grep/find/ls (no file-write tool), so I'll deliver the complete plan inline rather than to a file.

# Rust Wayland Desktop Shell — Architecture Plan

Target: a **wlroots-based compositor** (the Wayland *server*). The shell is a set of **Wayland client processes** that connect to it — a status bar, an app launcher, and a notification daemon. Everything below follows from that one framing.

---

## 1. Architectural stance (the decision everything else rests on)

The compositor owns the GPU/DRM/input and is the Wayland server. The shell components are **clients**: they open a Wayland connection, create surfaces, render their own pixels, and hand buffers to the compositor. They do **not** implement compositor protocols. Notifications are **not** a Wayland protocol at all — they're **D-Bus** (`org.freedesktop.Notifications`). App launching is **process spawning** with the right environment, not a Wayland request. Keeping these three transport distinctions straight prevents the most common design mistakes.

---

## 2. Process structure

**Recommendation: separate processes, one per concern, sharing a common library crate, coordinated by a lightweight session supervisor.**

| Process | Lifetime | Role |
|---|---|---|
| `shell-bar` | long-lived | status bar (layer-shell panel) |
| `shell-notifd` | long-lived | notification daemon (owns `org.freedesktop.Notifications`) |
| `shell-launcher` | transient | spawned on keybind, exits on selection/escape |
| `shell-session` | long-lived (optional) | supervisor: spawn/restart, single-instance, config reload |
| `shell-core` | library (not a process) | config, theme, IPC types, D-Bus helpers, render abstractions |

**Why separate processes (not one monolith):**
- The notification daemon is a **persistent D-Bus service** that must survive the launcher closing — they can't share a lifetime.
- The launcher is **transient** (spawn → select → exit); the bar is **always-on**. Different lifecycles argue for different processes.
- **Isolation:** a crash in the launcher's fuzzy matcher shouldn't take down the bar.
- **Idiomatic:** real shells are separate processes (sway + waybar + dunst + wofi/rofi). D-Bus **name ownership** naturally enforces single-instance for the daemon.

**Hybrid alternative (noted, not recommended):** one always-on process hosting bar + notifd, launcher spawned on demand. Saves one Wayland connection but couples crash domains and complicates the D-Bus service lifecycle. The shared `shell-core` crate already removes the main duplication cost, so the monolith's upside is small.

---

## 3. Protocols

### Consumed (as Wayland clients)

**Stable / core:**
- **`xdg-shell`** — base surface/window protocol (launcher window; some bar styles).
- **`xdg-output`** (`zxdg_output_v1`) — per-output logical geometry + scale. **Required** to position the bar correctly across multiple monitors and handle fractional scaling.
- **`xdg-decoration`** — server-side decorations (optional).
- **`viewporter`** — surface scaling for fractional DPI.
- **`text-input` / `input-method`** (`zwp_text_input_v3` / `zwp_input_method_v2`) — IME-capable text entry for the **launcher**. Essential for a good launcher.
- **`xdg-activation`** (`xdg_activation_v1`) — request focus activation when the launcher launches/activates a window.
- **`idle-inhibit`** — prevent screensaver during presentation (optional).
- **`screencopy`** (`zwlr_screencopy_manager_v1`) — overview thumbnails (optional).

**wlroots-specific (unstable, `zwlr_*`) — the ones that matter:**
- **`wlr-layer-shell`** (`zwlr_layer_shell_v1`) — **critical for the status bar**. Anchors a panel to a screen edge in a layer (background/bottom/top/overlay) with an exclusive zone, so it isn't a normal mapped window. This is what waybar/swaybar/dunst use. Also used for notification **overlay** popups.
- **`wlr-foreign-toplevel-management`** (`zwlr_foreign_toplevel_management_v1`) — see/control other clients' windows (title, app-id, states; activate/close). **Critical for the bar** (focused-window title, workspace/output indicators) and for window-switching in the launcher. wlroots implements it.
- **`wlr-output-management`** — configure outputs (optional, only if you build a display-config UI).

### Implemented (as servers)

- **None as Wayland protocols.** The shell is client-side.
- **`org.freedesktop.Notifications` (D-Bus)** — implemented by `shell-notifd`. Methods: `Notify`, `CloseNotification`, `GetServerInformation`, `GetCapabilities`; signals: `NotificationClosed`, `ActionInvoked`. This is the freedesktop notification spec — the actual "notification protocol."
- Optionally a custom **D-Bus interface** (`org.shell.*`) for cross-component control (§5).

**Portability caveat:** `wlr-layer-shell` and `wlr-foreign-toplevel-management` are **wlroots extensions**, not core Wayland. They won't work on GNOME/KDE. Since the target is a wlroots compositor, this is fine — but document it.

---

## 4. Rendering

**Recommendation: `smithay-client-toolkit` (sctk) for Wayland plumbing + software 2D rendering for bar/notifd, with `wgpu` as a later upgrade for the launcher.**

- **sctk** handles xdg-shell, layer-shell, xdg-output, and event-loop integration — the idiomatic Rust client toolkit for wlroots-style compositors. Don't hand-roll the event loop.
- **Bar & notifications: software rendering** into a `wl_shm` buffer. The bar is mostly static (redraw on state change + a 1 Hz clock); notifications are static popups. CPU rendering is simpler, dependency-light, and entirely sufficient. Use a small 2D rasterizer (`tiny-skia` or a custom blitter) + **`softbuffer`** to present.
- **Text:** `fontdb` + `swash` (pure Rust shaping/rasterization). If you need production-grade shaping/hinting later, `pangocairo` is the higher-fidelity (C-dep) option.
- **Launcher: `wgpu`** only if you want smooth list scrolling / fade animations. Start software; add GPU when the UX demands it. Keep a `Renderer` trait so backends are swappable.

Remember: the **compositor does the final compositing**. "Rendering" in the shell just means producing pixel buffers for layer-shell/xdg surfaces.

---

## 5. IPC between components

**Recommendation: D-Bus (session bus) as the primary backbone.**

Rationale:
- Notifications **already require** D-Bus, so the dependency is unavoidable.
- D-Bus gives, for free: **name ownership** (single-instance enforcement), **signals** (broadcast events), **method calls** (RPC), and **introspection**.
- It's the desktop standard — `notify-send`, scripts, and other tools interoperate.

Use cases:
- **App → `shell-notifd`:** `org.freedesktop.Notifications.Notify(...)`.
- **`shell-notifd` → `shell-bar`:** a D-Bus signal so the bar shows an unread-notification badge.
- **`shell-bar` → `shell-launcher`:** a method call to open the launcher (or the compositor keybind just execs it directly — simplest for a transient launcher).
- **`shell-session` → components:** `Reload()` / `Quit()` methods; config hot-reload via signal or `notify`/inotify.

**What does NOT go over IPC:**
- The bar gets **window/workspace/output state directly from the compositor** via `wlr-foreign-toplevel-management` + `xdg-output` — not via a shell IPC channel. (Caveat: *workspaces* are compositor-specific; on sway use **sway-ipc/i3-ipc**, on river its IPC. Flag this as a compositor-integration point.)
- The launcher **spawns apps** via `std::process::Command` with `WAYLAND_DISPLAY` / `XDG_CURRENT_DESKTOP` set — no Wayland request needed.

A custom Unix socket is only justified for a high-frequency internal firehose; D-Bus is sufficient and far more interoperable.

---

## 6. Build order

Each phase is independently shippable and testable.

**Phase 0 — Scaffold.** Cargo workspace, `shell-core` (config load, theme, D-Bus helper, IPC types), and a minimal "hello surface" sctk client. *Milestone: a solid-color layer-shell surface appears.*

**Phase 1 — Status bar.** Layer-shell top/bottom surface with exclusive zone, anchored per output via `xdg-output`. Modules: clock, focused-window title (via `wlr-foreign-toplevel-management`), output/workspace indicator. Software rendering; redraw on state change + periodic. *Milestone: bar shows time + focused title across multiple outputs.*
> **Bar first** because it validates the riskiest integration — layer-shell + multi-output + foreign-toplevel — early, and establishes the rendering/text/IPC plumbing that notifications and launcher reuse.

**Phase 2 — Notification daemon.** Implement `org.freedesktop.Notifications`. Render popups as layer-shell **overlay** surfaces; handle queue/stack/expiry, click-to-activate (via `xdg-activation` or foreign-toplevel), action buttons. *Milestone: `notify-send` works; popups appear, dismiss on click/timeout.*

**Phase 3 — App launcher.** Centered overlay/xdg-shell popup; text entry via `zwp_text_input_v3`; enumerate apps from `.desktop` files (XDG spec); fuzzy filter; Enter launches (`process::Command`), Esc closes. *Milestone: open via keybind, type to filter, Enter launches an app.*

**Phase 4 — Integration & polish.** `shell-session` supervisor (single-instance via D-Bus name, restart-on-crash, ordered startup); config hot-reload; theming consistency; fractional scaling (`viewporter` + `xdg-output` scale); tray support (StatusNotifierItem over D-Bus); optional `wgpu` animations. *Milestone: full usable session; components restart independently; config reload works.*

**Testing:** unit-test pure logic (layout, fuzzy filter, config, D-Bus message shaping) without a compositor. Integration-test against the real wlroots compositor headless (`WLR_BACKENDS=headless`), driven by `notify-send` and synthetic input. Use `wayland-info` / `weston-info` to verify protocol advertisement. (Note: `weston` does **not** implement layer-shell, so layer-shell tests need a wlroots-based compositor.)

---

## 7. Workspace layout & key dependencies

```
shell/
  Cargo.toml              # workspace
  crates/
    shell-core/           # config, theme, IPC types, D-Bus helpers, render abstractions
    shell-bar/            # status bar binary
    shell-notifd/         # notification daemon binary
    shell-launcher/       # app launcher binary
    shell-session/        # (optional) supervisor
```

Key crates: `smithay-client-toolkit`, `wayland-client` + `wayland-protocols` + `wayland-protocols-wlr` (layer-shell, foreign-toplevel, output-management), `zbus` (async D-Bus), `tokio`/`smol`, `tiny-skia`/`softbuffer` (2D), `swash`+`fontdb` (text), `serde`+`toml` (config), `notify` (hot-reload), `tracing`.

**Key architectural decision to lock early — the async/sync bridge:** sctk's event loop is synchronous (callback/poll-based), while `zbus` is async. Recommended: run sctk on the main thread and `zbus` on a `tokio` runtime, bridged via channels — or use `smol`/`async-io` to integrate the Wayland fd into a single-threaded reactor (cleaner, no thread bridging). Decide this in Phase 0; it shapes every component.

---

## 8. Risks / open decisions

1. **Async bridge** (above) — lock it in Phase 0.
2. **Workspace semantics are compositor-specific** — foreign-toplevel gives windows, but workspaces need sway-ipc/river-IPC or a custom protocol. Decide target compositor(s) early.
3. **wlroots-only protocols** — layer-shell/foreign-toplevel won't port to GNOME/KDE; document the target.
4. **Text shaping quality** — `swash` is good enough to start; budget for `pangocairo` if fidelity matters.
5. **Single-instance** — rely on D-Bus name ownership for the daemon; for the bar/launcher, the supervisor or compositor config should enforce one instance.

---

**Summary:** Three separate client processes (bar, notifd, launcher) over a shared `shell-core` crate, supervised optionally by `shell-session`. Consume `xdg-shell` + `wlr-layer-shell` + `wlr-foreign-toplevel-management` + `xdg-output` (+ `text-input`, `xdg-activation` for the launcher); implement **only** the D-Bus `org.freedesktop.Notifications` service. Render with sctk + software 2D (wgpu later for the launcher). IPC over D-Bus. Build order: **scaffold → bar → notifications → launcher → integration**, chosen so the riskiest Wayland integration (layer-shell + multi-output + foreign-toplevel) is validated first and reused by everything after.

Since this harness has no file-write tool, the plan is delivered inline above. If you'd like, I can restructure it into a specific format (e.g., a phased task list, a `DESIGN.md` outline, or a crate-by-crate breakdown) — just say the word.

### Answer J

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

### Answer K

Designing a Wayland desktop shell in Rust requires a careful balance between low-level protocol handling and high-level UI development. Since you are targeting a `wlroots`-based compositor, you should lean heavily on the `wlr-*` protocols to ensure your components behave like a cohesive desktop environment.

### 1. Process Structure
To ensure stability, use a **multi-process architecture**. If the launcher crashes, the status bar and the compositor itself should remain unaffected.

*   **Compositor (The Host):** The core process managing the `wlroots` instance, input, and the rendering of all surfaces.
*   **Status Bar (The Persistent Client):** A long-running process that connects to the compositor. It uses the `wlr-layer-shell` protocol to anchor itself to an edge (e.g., top or bottom) and remains visible.
*   **Launcher (The Transient Client):** An on-demand process. It is spawned (perhaps by a compositor keybind), requests a centered position via `layer-shell`, and exits once an application is selected or the user hits `Esc`.
*   **Notification Daemon (The Background Service):** A long-running service that listens for system-wide signals and manages its own Wayland surfaces (toasts/popups).

---

### 2. Protocols
The communication between components is handled through three distinct layers:

#### A. Compositor $\leftrightarrow$ Shell Components (Wayland Protocols)
*   **`wlr-layer-shell-unstable-v1`**: **Crucial.** This is what allows your bar and launcher to exist on specific "layers" (background, bottom, top, overlay) and be anchored to screen edges rather than behaving like standard application windows.
*   **`wlr-foreign-toplevel-management-unstable-v1`**: Useful if you want your status bar to show window titles or allow task switching.
*   **`wlr-output-management-unstable-v1`**: To ensure the bar and launcher correctly respond to monitor changes (plugging/unplugging screens).

#### B. Applications $\leftrightarrow$ Notification Daemon (System IPC)
*   **D-Bus (`org.freedesktop.Notifications`)**: Do not reinvent the wheel here. By implementing this standard D-Bus interface, every existing Linux application (browsers, system tools) will be able to send notifications to your daemon automatically.

#### C. Shell $\leftrightarrow$ System (System Integration)
*   **D-Bus**: For launching applications (via `org.freedesktop.portal.Desktop`) and interacting with settings/power management.

---

### 3. Rendering Stack
For a modern Rust implementation, I recommend the following stack:

*   **Core Wayland Bindings:** `wayland-client` and `wayland-server` (the industry standard in Rust).
*   **Compositor Backend:** `wgpu`. It provides a high-performance, type-safe abstraction over Vulkan, Metal, and GL, which is ideal for a `wlroots` compositor.
*   **UI Frameworks (The "Look"):**
    *   **For the Status Bar:** `iced` or `slint`. These are retained-mode UI libraries that are excellent for layouts that update periodically (like clock or CPU usage).
    *   **For the Launcher:** `egui`. An immediate-mode UI that is incredibly easy to use for transient, highly interactive search interfaces.
    *   **For Notifications:** `tiny-skia` or `vello`. For lightweight, high-quality 2D vector graphics (rounded corners, shadows, animations) without the overhead of a full UI framework.

---

### 4. IPC Strategy Summary
| Link | Mechanism | Purpose |
| :--- | :--- | :--- |
| **App $\rightarrow$ Notify Daemon** | **D-Bus** | Standardized notification delivery. |
| **Launcher $\rightarrow$ App** | **D-Bus / `std::process`** | Launching the selected application. |
| **Client $\rightarrow$ Compositor** | **Wayland Protocols** | Positioning, layering, and rendering surfaces. |
| **Bar $\rightarrow$ System** | **Unix Sockets / D-Bus** | High-frequency data (battery, network, etc.). |

---

### 5. Recommended Build Order
Don't build the compositor first; build the "environment" to test it.

1.  **Phase 1: The Layer-Shell Host**
    *   Build a minimal `wlroots` compositor in Rust.
    *   **Requirement:** It *must* support the `wlr-layer-shell` protocol. Without this, you cannot build a functional shell.

2.  **Phase 2: The Notification Daemon (The "Service" Test)**
    *   Implement a process that runs a D-Bus server (`org.freedesktop.Notifications`).
    *   When a D-Bus call is received, have it spawn a simple `layer-shell` client that draws a colored box on the screen.
    *   *Goal:* Validates the IPC bridge from Apps $\rightarrow$ D-Bus $\rightarrow$ Wayland.

3.  **Phase 3: The Status Bar (The "Persistent" Test)**
    *   Build a client using `layer-shell` anchored to the top.
    *   Implement a simple data loop (e.g., displaying the time).
    *   *Goal:* Validates persistent UI and layout anchoring.

4.  **Phase 4: The Launcher (The "Interaction" Test)**
    *   Build a centered `layer-shell` client.
    *   Implement a basic search (parsing `.desktop` files) and use `std::process::Command` to launch them.
    *   *Goal:* Validates transient UI and application execution.

5.  **Phase 5: Theming & Polish**
    *   Implement a shared configuration file (TOML/JSON) so that all three components share the same colors, fonts, and corner radii.

### Answer L

Designing a desktop shell for a `wlroots`-based compositor requires a decoupled architecture where components act as independent Wayland clients. This ensures that a crash in the launcher doesn't take down your status bar or the entire session.

Here is the architectural plan for a Rust-based Wayland desktop shell.

---

### 1. Process Structure
The shell will follow a **multi-process micro-service model**. Each component runs as its own independent process, communicating via standard Linux IPC.

*   **Compositor (Host):** The `wlroots` instance (e.g., Sway, Hyprland) acting as the Wayland Display Server.
*   **Status Bar (Client):** A long-running process that renders a layer surface at the edge of the screen.
*   **Launcher (Client):** An on-demand process (or a resident one that hides) that renders a popup/overlay surface.
*   **Notification Daemon (Service):** A background process that implements the `org.freedesktop.Notifications` D-Bus interface and manages notification surfaces.

### 2. Communication Strategy (Protocols & IPC)

To make these processes work as a cohesive "desktop," we use a tiered communication approach:

#### A. Wayland Protocols (Client $\leftrightarrow$ Compositor)
Since these are shell components, they must use specific Wayland extensions to control their placement and behavior:
*   **`wlr-layer-shell`:** **Critical.** This allows the status bar to be "anchored" to an edge (top/bottom) and tells the compositor to reserve space so windows don't overlap it. It also allows the notification daemon to set "layers" (e.g., `overlay` for notifications).
*   **`wlr-foreign-toplevel-management`:** Allows the Status Bar to listen to compositor events (e.g., "window focused," "workspace changed") to display active window titles or workspace indicators.
*   **`wlr-output-management`:** Allows components to react to monitor hotplugging or resolution changes.

#### B. D-Bus (Component $\leftrightarrow$ Component & System)
D-Bus is the glue for high-level desktop logic:
*   **Notifications:** The Daemon implements the standard Freedesktop D-Bus spec. Any app (Firefox, Spotify) can send a notification without knowing the daemon exists.
*   **Shell Commands:** The Status Bar can emit D-Bus signals (e.g., `org.shell.Control.ToggleLauncher`) which the Launcher listens for.

#### C. Unix Domain Sockets (High Frequency)
For extremely low-latency data (e.g., a volume slider in the bar communicating with a sound server like PipeWire), direct Unix sockets or PipeWire's own IPC are preferred over D-Bus.

### 3. Rendering Stack
Since we are using Rust, we want a modern, GPU-accelerated stack.

*   **Core Library:** `wgpu` (WebGPU implementation in Rust). It provides a safe, high-performance abstraction over Vulkan/Metal/DX12.
*   **UI Framework:** 
    *   **`iced`:** A great choice for a "retained" style UI. It is inspired by Elm and is very robust for desktop applications.
    *   **`egui`:** An "immediate mode" UI. Faster to prototype, but can be more CPU intensive if not handled carefully.
*   **Vector Graphics:** `vello` or `piet-gpu`. These are high-performance, GPU-accelerated 2D vector engines that integrate well with `wgpu`.

### 4. Component Specifications

| Component | Primary Protocol | Rendering Strategy | Key Responsibility |
| :--- | :--- | :--- | :--- |
| **Notification Daemon** | `wlr-layer-shell` (overlay) + D-Bus | Layered popups via `wgpu` | Managing notification queues, timers, and D-Bus requests. |
| **Status Bar** | `wlr-layer-shell` (top/bottom) + `wlr-foreign-toplevel` | Persistent edge surface | Displaying system info (CPU, RAM, Clock) and workspace state. |
| **Launcher** | `wlr-layer-shell` (overlay/popup) | Centered/Floating surface | Searching apps (via `bwrap` or `dex`), executing processes, and handling input. |

---

### 5. Development Roadmap (Build Order)

To avoid circular dependencies and testing bottlenecks, build in this order:

#### Phase 1: The Foundation (The "Plumbing")
1.  **Workspace Setup:** Set up a Rust project with `wayland-client`, `smithay-client-toolkit` (SCTK), and `wgpu`.
2.  **Layer Shell Integration:** Implement a minimal "Hello World" window that uses `wlr-layer-shell` to anchor itself to the top of the screen. If you can't get a window to stay at the top, you can't build a bar.

#### Phase 2: The Notification Daemon (The "Service")
1.  **D-Bus Implementation:** Implement the `org.freedesktop.Notifications` interface using the `zbus` crate.
2.  **Rendering Logic:** When a D-Bus signal is received, spawn a `wgpu` surface using `wlr-layer-shell` to show the message.

#### Phase 3: The Status Bar (The "Information Hub")
1.  **Data Aggregation:** Implement modules to fetch system data (using crates like `sysinfo`).
2.  **Compositor Listening:** Use `wlr-foreign-toplevel-management` to detect when you switch workspaces.
3.  **UI Layout:** Build the actual bar UI using `iced`.

#### Phase 4: The Launcher (The "Action")
1.  **Search Logic:** Implement a basic search (e.g., reading `/usr/share/applications/*.desktop`).
2.  **Process Spawning:** Use `std::process::Command` to launch applications.
3.  **Focus Management:** Ensure the launcher grabs keyboard focus correctly via Wayland protocols.

#### Phase 5: Integration & Polish
1.  **Theming:** Implement a shared CSS-like or TOML-based theming engine so all three components share colors/fonts.
2.  **Lifecycle Management:** Create a small "Session Manager" script or service that ensures all three processes start on login and restart if they crash.
