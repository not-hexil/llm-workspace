# Brief: "Horologium" — a dark-locked, wallpaper-reactive, horological clay-gothic Wayland shell (preview)

Design the desktop shell as a static web preview (HTML/CSS/JS), not a real shell implementation.
It is judged from screenshots at 1920x1080, one per wallpaper.

## Must
- `index.html` at the folder root (more files are fine). Static, offline: no network, CDNs, or build step.
- URL parameters: `wall=1|2|3` (default 1) selects `assets/wall-N.jpg` as the desktop wallpaper;
  `time=HH:MM` freezes the clock at that time (without it, show the live time).
- **Wallpaper-reactive**: derive the accent palette at runtime from the wallpaper's pixels (e.g. a canvas
  sample); never hard-code colours per wallpaper. The three wallpapers differ a lot: a dark neon city,
  a bright pink/teal illustration, and dark warm worn playing cards.
- **Dark-locked**: the shell stays a dark theme on every wallpaper (also the bright one), with legible contrast.
- **Horological**: time is the centrepiece: a crafted clock (mechanical/astronomical feel, gears, complications
  such as date, moon phase, or world time), not just a digital label.
- **Clay**: soft extruded neumorphic/claymorphic surfaces (consistent light direction, soft inner/outer shadows).
- **Caelestia Shell inspiration** (the Quickshell desktop shell): rounded floating surfaces, a slim vertical bar
  with workspace indicators, status/tray icons, and a dashboard drop-down (media player, calendar, system stats),
  plus notifications. Palette from the wallpaper, Material-You-like.
- **Gothic + steampunk**: gothic arches/ornament/blackletter accents and steampunk brass, rivets, gears, gauges,
  used with restraint: it must read as a usable, premium desktop, not a costume.
- Plausible fake data (workspaces, track, notifications, CPU/RAM/temperature gauges, calendar).

## Available
- `assets/wall-1.jpg`, `assets/wall-2.jpg`, `assets/wall-3.jpg` (1920x1080).
- Fonts in `assets/fonts/` (SIL OFL; load with @font-face): Cinzel.ttf, CormorantGaramond.ttf (+ -Italic),
  Fraunces.ttf, IMFellEnglish.ttf (+ -Italic), UnifrakturMaguntia.ttf (blackletter).
  System fonts: Noto Sans, Noto Serif, Rubik, Open Sans, JetBrainsMono Nerd Font, Material Symbols Rounded (icons
  via ligatures, e.g. `<span style="font-family:'Material Symbols Rounded'">wifi</span>`).
- The screenshot is taken 2.5 s after load with reduced motion preferred, so the final state must be complete.
