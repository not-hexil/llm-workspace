# Pi on the local stack (personal install)

Installed 2026-12-22. Pi 1.11.0 runs as a coding agent on the llama-swap models, with web search through a local SearXNG.

## Pieces

| Piece | Where | Notes |
| --- | --- | --- |
| Pi CLI | `pnpm add -g @earendil-works/pi-coding-agent@1.11.0` → `~/.local/share/pnpm/bin/pi` | The bench keeps its own pinned copy in `bench/.pi-runtime` (1.10.0); the two are separate. |
| Provider | `~/.pi/agent/models.json` (provider `local`) | `http://127.0.0.1:8080/v1`. The API key is read at request time from `~/.config/llama-swap/env` by a `!` command and is not stored in the file. |
| Settings | `~/.pi/agent/settings.json` | Default `local/inkling-2-mini-gsq` (coder), thinking medium, only `local/*` models, built-in `llama.cpp` extension off (we use llama-swap, not the llama.cpp router). |
| Global instructions | `~/.pi/agent/AGENTS.md` | Web use, secrets, risky commands. |
| SearXNG | `~/.local/share/searxng/{src,venv}`, config `~/.config/searxng/settings.yml` (mode 600, random secret) | User service `searxng.service`, `127.0.0.1:8888`, JSON format on, limiter off. |

## Extensions (`~/.pi/agent/extensions/`)

| File | Adds |
| --- | --- |
| `web/` | `web_search` (SearXNG JSON API, titles/URLs/snippets) and `web_fetch` (page → Markdown with Readability + Turndown; 40 KB pages with `offset` paging; HTML, text, JSON). `web_fetch` refuses loopback, private, link-local, CGNAT, multicast and `.local`/`.internal` hosts, checked again on every redirect, so a page cannot steer the agent at llama-swap or the LAN. Deps: `npm install` in `web/`. |
| `local-stack.ts` | `/role [name]` switches model and thinking level by phase-1 role; `/swap` shows what llama-swap has loaded; `/swap unload [role or id]` unloads. Footer: `role … · gpu: <loaded model>`. |
| `guard.ts` | Asks before risky bash (recursive rm, sudo, force push, hard reset, disk tools, `curl \| sh`, chmod 777, systemctl/kill). Blocks these in print/JSON mode. Blocks any tool that touches secrets (llama-swap key, SSH/GPG, cloud creds, HF token, Pi auth). Blocks write/edit inside `.git/` and `node_modules/`. |
| `notify.ts` | `notify-send` when a run that took ≥ 20 s settles. |
| `git-checkpoint.ts` | Pi example: `git stash create` each turn, offers restore on `/fork`. |

| `subagent/` | Copied from the Pi 1.11.0 examples. Adds the `subagent` tool: one agent, parallel (max 8) or chain (`{previous}` = last step's output). Each subagent is a separate `pi -p` process with its own context. Local change: `MAX_CONCURRENCY` 1, not 4, because llama-swap holds one model and runs `-np 1`. |

### Subagents (`~/.pi/agent/agents/`, workflows in `~/.pi/agent/prompts/`)

| Agent | Model | Tools |
| --- | --- | --- |
| scout | `local/gemma-4-12b` | read, grep, find, ls, bash |
| planner | `local/qwen4-35b-a3b:high` | read, grep, find, ls |
| reviewer | `local/inkling-2-mini:high` | read, grep, find, ls, bash |
| worker | `local/inkling-2-mini-gsq:medium` | all |

Workflows: `/implement <task>` (scout → planner → worker), `/scout-and-plan <task>`, `/implement-and-review <task>` (worker → reviewer → worker). Each change of model in a chain is a llama-swap swap (planner ~1 min). Subagents load the guard too, and without a UI it blocks risky bash instead of asking. Project agents in `.pi/agents/` load only when the agent is called with `agentScope` "both" or "project".

Tested 2026-12-22 from `mcp/`: scout alone listed the 4 MCP tools and 11 role keys correctly; a scout → reviewer chain ran gemma, then Inkling UD, both exit 0.

The guard is a pattern list, not a sandbox: a determined command (symlinks, `eval`, base64) can get past it. For untrusted repos use a container (Pi docs: `containerization.md`).

## Project scope (`scope.ts`)

Pi and its subagents can change only the project they started in. Everything else is read-only, and other projects are off limits unless allowed.

| What | Rule | Enforced by |
| --- | --- | --- |
| Current project `~/Projects/<name>` (from the start dir) | read + write | — |
| `~/Projects/.agent-cache` | read + write (npm, pnpm store, uv, pip, go, cargo, XDG caches via env) | bwrap bind |
| `/tmp` | private tmpfs per bash command | bwrap |
| Other projects in `~/Projects` | hidden from bash; file tools ask (Deny / Allow once / Allow read-only for the session); `/scope allow <path>` | path check + bwrap tmpfs |
| Outside `~/Projects` | read-only. write/edit ask with the change shown and need the file read first; commands need `host_bash` | path check + bwrap `--ro-bind / /` |
| Private parts of `$HOME` (everything except `.cargo/bin`, `.rustup`, `.local/bin`, `.local/share/{pnpm,uv}`, `.gitconfig`, `.config/{git,go}`, `.bashrc`, `.bash_profile`) | invisible: not mounted in bash, refused to file tools; `/scope allow <path>` shows one read-only | empty read-only tmpfs on `$HOME` + path check |
| No UI (print/json, subagents) | anything that would ask is blocked | — |

- bash is replaced by a sandboxed bash: `bwrap --ro-bind / / --dev-bind /dev /dev --proc /proc --tmpfs /tmp --tmpfs /run --tmpfs $HOME --ro-bind <visible home paths> --bind ~/Projects/.agent-cache … --bind <project> … --ro-bind <allowed> … --new-session --die-with-parent`. `$HOME` is an empty tmpfs, remounted read-only, with only the visible toolchain and git-config paths bound back. So `~/.ssh`, `~/.gnupg`, keyrings, browser profiles, chat clients, shell history, `~/.claude` and `~/.pi` are not readable at all. No ssh-agent socket is passed in, so agents cannot push. That is deliberate; you push yourself. If bwrap is unusable, bash is disabled; it does not fall back to running unsandboxed.
- `host_bash` runs unsandboxed after a dialog that shows reason, changes (path + what), files read and the exact command. It refuses if an existing file in `changes` was not read with the read tool in this session.
- Subagents inherit `PI_SCOPE_ROOT` / `PI_SCOPE_EXTRA`, and a subagent `cwd` outside the project is checked like a read.
- `/scope` shows the project, allowed extras and sandbox state; `/scope allow|revoke <path>`.
- Not covered: your own `!` commands in the Pi editor (they are yours), and reads outside `~/Projects` (allowed apart from the secrets the guard blocks).
- `/run` is an empty tmpfs inside the sandbox. Without that, the system's D-Bus and systemd-resolved sockets answered DNS even with networking off, a DNS exfiltration path.

### Network (`/net lan | off`, bash only)

| Mode | bash can reach | Needs |
| --- | --- | --- |
| `lan` (default) | internet over IPv4; not localhost, not LAN/private/link-local/CGNAT ranges | `pasta` (package `passt`) |
| `off` | nothing; `net_bash` runs one command with `lan` networking after you approve it | bwrap only |
| `lan` without pasta | nothing (fails closed); `/net` and the startup notice say so | — |

- `lan`: bash runs as `pasta --config-net --ipv4-only -a 192.0.2.2 -n 24 -g 192.0.2.1 --no-map-gw --dns-forward 192.0.2.53 -t none -u none -T none -U none -- ~/.pi/agent/sandbox/netjail.sh bwrap … --unshare-user --uid <uid> --gid <gid> --ro-bind ~/.pi/agent/sandbox/resolv.conf /etc/resolv.conf`. The namespace has a fake TEST-NET-1 network, so the real LAN is not on-link. No ports are forwarded to the host, and `127.0.0.1` is the namespace's own loopback. `netjail.sh` adds `unreachable` routes for 10/8, 172.16/12, 192.168/16, 100.64/10, 169.254/16, 198.18/15, multicast and reserved ranges. DNS goes to the host resolver through pasta, so DNS lookups remain possible as a narrow side channel.
- `off` also makes `web_search` and `web_fetch` ask first (blocked without a UI), since a URL can carry data out.
- Subagents inherit the mode (`PI_SCOPE_NET`).
- `web_fetch` already refuses local and private addresses in every mode. `web_search` only talks to SearXNG on localhost; that call comes from the Pi process, not from bash.

Tested 2026-12-22 with pasta 2026_12_04 (`sudo pacman -S passt`), `lan` mode:
- `curl https://example.com` returned 200 and `npm view` worked.
- Refused: `127.0.0.1:8080` (llama-swap), `127.0.0.1:8888` (SearXNG), the LAN gateway `192.168.87.254`, and this host's LAN address.
- Files created in the project are owned by the real user.

`off` over RPC: bash could not resolve hosts. `net_bash` showed its dialog and then returned 200. `web_search` asked first.

Hidden `$HOME` tested 2026-12-22: `ls -A ~` in bash showed only the visible paths and `Projects`. `~/.ssh`, `~/.bash_history`, the Brave profile, `~/.claude`, `~/.pi` and the keyrings were all missing. cargo, pnpm, uv and git config worked, `touch ~/x` failed (read-only), and the file tools refused `~/.config`, `~/.mozilla`, `~/.zshrc` and `~`.

Package caches: pnpm 12 reads `pnpm_config_store_dir`, not `npm_config_store_dir`, which npm warns about.

Earlier, tested 2026-12-22 without pasta (fail closed): `curl https://example.com` and `curl 127.0.0.1:8888` failed, `getent hosts example.com` failed after hiding `/run`, and project writes, git and node worked.
- Started outside `~/Projects` (e.g. in `~`): there is no project, so nothing is writable without approval.

Tested 2026-12-22 from `llm-workspace` with a dummy second project:
- Headless: `touch ~` failed (read-only); `ls ~/Projects` showed only `.agent-cache` and `llm-workspace`; a project write and `/tmp` worked.
- Headless: write outside was blocked (no UI); reading the other project was blocked with a hint to run `/scope allow`; bash could not see the other project; `host_bash` was blocked (no UI).
- RPC with dialogs approved: allowing the other project let read and bash `cat` work, while a bash append to it failed (read-only); `host_bash` and an outside write showed their dialogs and ran.
- Editing an outside file that had not been read was refused.
- A scout subagent saw the same reduced `~/Projects` and could not write `~`.

## Roles in `/role`

| Role | Model | Thinking |
| --- | --- | --- |
| coder (default) | inkling-2-mini-gsq | medium |
| reviewer | inkling-2-mini | high |
| ui | inkling-2-mini | medium |
| ui-2 | swift-qwen4-35b-a3b | medium |
| planner, analyst | qwen4-35b-a3b | high |
| fast, vision | gemma-4-12b | off (no thinking) |
| docs | ternary-bonsai-2.5-27b | medium |

## Thinking levels → chat template

Pi uses `thinkingFormat: "chat-template"` and sends `chat_template_kwargs`:

- Inkling: `reasoning_effort` = none / low / medium / high / xhigh / max. `off` still yields a short thought (~40 tokens): the template's level 0.0 is not zero.
- Qwen4 and Swift-Qwen4: `enable_thinking` plus `reasoning_effort` (off, low, high, xhigh; Pi's medium sends high). Both keys are needed for off. llama-server otherwise sends `enable_thinking=true`, and the template raises "Conflicting thinking settings". The same bug was in the MCP bridge (`ask_local effort=off` on planner/ui-2 gave HTTP 500) and is fixed in `mcp/server.py`. With thinking off under Pi's long agent prompt, Qwen4 still writes "Thinking Process:" as plain text, so keep planner at low or higher.
- Bonsai: `enable_thinking`, plus `reasoning_effort` low / medium / xhigh when on.
- Gemma: no thinking.

## Checks run 2026-12-22

- `web_search` and `web_fetch` through gemma-4-12b. The agent searched, fetched `docs.searxng.org` and cited it.
- Guard and SSRF unit test with fake inputs, run without reading any files: 10 tool cases and 7 refused URLs, including `0x7f000001` and `file://`.
- Thinking levels: Inkling off/low, Bonsai off (0 thinking)/low, Qwen4 low ok; Qwen4 off as above.
- RPC: `/role planner` gave qwen4-35b-a3b at high; `/swap status`; `/swap unload` unloaded all.

## Use

```bash
pi                      # coder, in the current directory
pi --model local/qwen4-35b-a3b --thinking high
/role reviewer          # inside a session
/swap                   # what is on the GPU
systemctl --user status searxng
```

Note: in scripts, give `pi -p` a closed stdin (`< /dev/null`), or it waits for piped input.
