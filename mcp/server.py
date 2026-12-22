"""local-llm MCP bridge: lets Claude Code delegate tasks to local models behind llama-swap.

Requires mcp>=2 (MCPServer, formerly FastMCP). Env: LLAMA_SWAP_URL, LLAMA_SWAP_API_KEY, LOCAL_LLM_FILE_ROOTS.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Literal

import httpx
from mcp.server.mcpserver import Context, MCPServer

BASE_URL = os.environ.get("LLAMA_SWAP_URL", "http://127.0.0.1:8080").rstrip("/")
API_KEY = os.environ.get("LLAMA_SWAP_API_KEY", "")                              # llama-swap apiKeys
MAX_FILE_BYTES = int(os.environ.get("LOCAL_LLM_MAX_FILE_BYTES", "400000"))      # per file
MAX_RETURN_CHARS = int(os.environ.get("LOCAL_LLM_MAX_RETURN_CHARS", "60000"))   # keep tool output sane
PROGRESS_EVERY = 64                                                               # tokens between progress pings
FILE_ROOTS = [Path(r).expanduser().resolve()
              for r in os.environ.get("LOCAL_LLM_FILE_ROOTS", "~/Projects").split(":") if r]
CHARS_PER_TOKEN = 3                     # conservative: real text averages ~4 chars/token
CTX_MARGIN = 1024                       # room for chat template + a minimal answer

ROLES: dict[str, str] = {
    "planner": "qwen4-35b-a3b",
    "architect": "qwen4-35b-a3b",
    "analyst": "qwen4-35b-a3b",         # phase 1 kept the planner as analyst (84.7 vs 72.6)
    "reviewer": "inkling-2-mini",       # phase 1: 97.6 (gpt-oss-20b 74.9)
    "coder": "inkling-2-mini-gsq",      # phase 1: 82.5, best on concurrency; weak on bare-metal
    "ui": "inkling-2-mini",
    "ui-2": "swift-qwen4-35b-a3b",      # phase 1 ui score 88.5; also a second opinion on bare-metal code
    "fast": "gemma-4-12b",
    "vision": "gemma-4-12b",
    "extraction": "gemma-4-12b",       # phase 1: F1 98.1
    "docs": "ternary-bonsai-2.5-27b",   # phase 1: best document writer (92.1), slow (~65 s), text only
}

# Must match -c in config.yaml.
MODEL_CTX: dict[str, int] = {
    "qwen4-35b-a3b": 131072,
    "gemma-4-12b": 131072,
    "inkling-2-mini": 65536,
    "inkling-2-mini-gsq": 65536,
    "swift-qwen4-35b-a3b": 65536,
    "ternary-bonsai-2.5-27b": 131072,
}

Effort = Literal["off", "low", "medium", "high", "max"]

# Each model family names its reasoning levels differently; one scale maps onto all of them.
# Gemma has no entry: it takes no reasoning setting, so effort is ignored for fast/vision.
EFFORT_KWARGS: dict[str, dict[str, dict]] = {
    "qwen4-35b-a3b": {
        # Qwen4's chat template accepts only xhigh, high, low and off; there is no medium level.
        # llama-server sends enable_thinking=true by default, and the template rejects that with "off".
        "off": {"enable_thinking": False, "reasoning_effort": "off"},
        "low": {"reasoning_effort": "low"},
        "medium": {"reasoning_effort": "high"},
        "high": {"reasoning_effort": "high"},
        "max": {"reasoning_effort": "xhigh"},
    },
    # Inkling's template maps names to a 0-0.99 thinking level (none 0, low 0.2, medium 0.7,
    # high 0.9, max 0.99); with no setting it uses 0.9, which is what phase 1 measured.
    "inkling-2-mini": {
        "off": {"reasoning_effort": "none"},
        "low": {"reasoning_effort": "low"},
        "medium": {"reasoning_effort": "medium"},
        "high": {"reasoning_effort": "high"},
        "max": {"reasoning_effort": "max"},
    },
    # Same mapping as the bench's qwen3.8 family (Bonsai is a ternary Qwen3.8-27B).
    "ternary-bonsai-2.5-27b": {
        "off": {"enable_thinking": False},
        "low": {"reasoning_effort": "low"},
        "medium": {"reasoning_effort": "medium"},
        "high": {"reasoning_effort": "xhigh"},
        "max": {"reasoning_effort": "xhigh"},
    },
}

EFFORT_KWARGS["inkling-2-mini-gsq"] = EFFORT_KWARGS["inkling-2-mini"]
EFFORT_KWARGS["swift-qwen4-35b-a3b"] = EFFORT_KWARGS["qwen4-35b-a3b"]   # same Qwen4 template

# Model-card sampling for Qwen with thinking off (the config.yaml defaults are the thinking-mode ones).
QWEN_NON_THINKING = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0, "presence_penalty": 1.5}

# httpx logs every request at INFO; keep stderr quiet unless something is wrong
logging.getLogger("httpx").setLevel(logging.WARNING)

mcp = MCPServer("local-llm")


def _resolve(model: str) -> str:
    return ROLES.get(model, model)


def _http() -> httpx.AsyncClient:
    # read=None: a swap + long reasoning run can take many minutes; streaming keeps it alive.
    headers = {"Authorization": f"Bearer {API_KEY}"} if API_KEY else {}
    return httpx.AsyncClient(base_url=BASE_URL, headers=headers,
                             timeout=httpx.Timeout(connect=10, read=None, write=60, pool=10))


def _inline_files(paths: list[str]) -> str:
    blocks = []
    for raw in paths:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            raise ValueError(f"use absolute paths (got {raw!r})")
        p = p.resolve()  # follow symlinks before the root check
        if not any(p.is_relative_to(root) for root in FILE_ROOTS):
            raise ValueError(f"{p} is outside LOCAL_LLM_FILE_ROOTS ({':'.join(map(str, FILE_ROOTS))})")
        if not p.is_file():
            raise ValueError(f"not a file: {p}")
        size = p.stat().st_size
        if size > MAX_FILE_BYTES:
            raise ValueError(f"{p} is {size} bytes; limit is {MAX_FILE_BYTES} (LOCAL_LLM_MAX_FILE_BYTES)")
        blocks.append(f'<file path="{p}">\n{p.read_text(encoding="utf-8", errors="replace")}\n</file>')
    return "\n\n".join(blocks)


def _build_body(model_id: str, prompt: str, system: str | None, files: list[str] | None,
                effort: Effort, max_tokens: int) -> dict:
    user = f"{_inline_files(files)}\n\n{prompt}" if files else prompt
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": user}]
    ctx_size = MODEL_CTX.get(model_id)
    if ctx_size:
        est = (len(user) + len(system or "")) // CHARS_PER_TOKEN
        if est > ctx_size - CTX_MARGIN:
            raise ValueError(f"prompt is ~{est} tokens; {model_id} context is {ctx_size}. "
                             "Send fewer or smaller files, or use a model with more context.")
        max_tokens = min(max_tokens, ctx_size - est)
    body: dict = {
        "model": model_id,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    kwargs = EFFORT_KWARGS.get(model_id, {}).get(effort)
    if kwargs:
        body["chat_template_kwargs"] = kwargs
    if effort == "off" and "qwen" in model_id:   # qwen4-*, swift-qwen4-*
        body.update(QWEN_NON_THINKING)
    return body


async def _complete(body: dict, ctx: Context | None) -> dict:
    """Stream one chat completion; return answer, reasoning and stats."""
    answer, reasoning = [], []
    finish, usage, timings = None, {}, {}
    n_tokens = 0
    t0 = time.monotonic()
    if ctx is not None:
        # No tokens stream during a model swap or prompt processing; ping once so the call shows life.
        await ctx.report_progress(progress=0, total=body["max_tokens"],
                                  message=f"{body['model']}: loading / processing prompt")
    async with _http() as client:
        async with client.stream("POST", "/v1/chat/completions", json=body) as r:
            if r.status_code != 200:
                text = (await r.aread()).decode(errors="replace")
                hint = " (check LLAMA_SWAP_API_KEY)" if r.status_code == 401 else ""
                raise RuntimeError(f"HTTP {r.status_code} from llama-swap{hint}: {text[:2000]}")
            async for line in r.aiter_lines():
                if not line.startswith("data: "):
                    continue
                payload = line[6:].strip()
                if payload == "[DONE]":
                    break
                chunk = json.loads(payload)
                usage = chunk.get("usage") or usage
                timings = chunk.get("timings") or timings
                for choice in chunk.get("choices", []):
                    delta = choice.get("delta", {})
                    if delta.get("content"):
                        answer.append(delta["content"])
                        n_tokens += 1
                    if delta.get("reasoning_content"):
                        reasoning.append(delta["reasoning_content"])
                        n_tokens += 1
                    finish = choice.get("finish_reason") or finish
                if ctx is not None and n_tokens and n_tokens % PROGRESS_EVERY == 0:
                    await ctx.report_progress(progress=n_tokens, total=body["max_tokens"],
                                              message=f"{body['model']}: {n_tokens} tokens")
    return {
        "answer": "".join(answer),
        "reasoning": "".join(reasoning),
        "finish": finish,
        "usage": usage,
        "timings": timings,
        "wall_s": time.monotonic() - t0,
    }


def _format(model_id: str, effort: str, res: dict, include_reasoning: bool) -> str:
    u, t = res["usage"], res["timings"]
    meta = (f"[model={model_id} effort={effort} finish={res['finish']} "
            f"prompt_tokens={u.get('prompt_tokens')} completion_tokens={u.get('completion_tokens')} "
            f"prompt_tok_s={t.get('prompt_per_second', 0):.0f} gen_tok_s={t.get('predicted_per_second', 0):.1f} "
            f"wall_s={res['wall_s']:.0f}]")
    if res["finish"] == "length":
        meta += "\nWARNING: hit max_tokens — the answer may be cut off; retry with a larger max_tokens or lower effort."
    if not res["answer"].strip():
        meta += "\nWARNING: empty answer (all tokens went to reasoning?)."
    out = res["answer"]
    if include_reasoning and res["reasoning"]:
        out = f"<reasoning>\n{res['reasoning']}\n</reasoning>\n\n{out}"
    if len(out) > MAX_RETURN_CHARS:
        out = out[:MAX_RETURN_CHARS] + f"\n…[truncated {len(out) - MAX_RETURN_CHARS} chars]"
    return f"{meta}\n\n{out}"


@mcp.tool()
async def ask_local(
    ctx: Context,
    prompt: str,
    model: str = "planner",
    system: str | None = None,
    files: list[str] | None = None,
    effort: Effort = "medium",
    max_tokens: int = 16384,
    include_reasoning: bool = False,
) -> str:
    """Send one task to a local model and return its answer.

    model: role — planner / analyst (Qwen4 35B-A3B, 128K ctx), reviewer / ui (Inkling-2-Mini UD,
           64K ctx, verbose), coder (Inkling-2-Mini GSQ, 64K), ui-2 (Swift-Qwen4, 64K),
           fast / vision / extraction (Gemma 4 12B, 128K ctx, best for summarising big files),
           docs (Ternary Bonsai 27B, 128K, best long-form writer, ~1 min per answer)
           — or a raw llama-swap model id.
    max_tokens: clamped to the model's context minus the prompt. Effort high on a whole file
                can spend 16–20K tokens on reasoning alone: use ~32768 there.
    files: ABSOLUTE paths; contents are inlined server-side (don't paste file contents into prompt).
    effort: off | low | medium | high | max — mapped to each model's reasoning levels.
    Switching to a model that isn't loaded costs a swap (tens of seconds to a few minutes): batch calls per model.
    Output is a draft from a weaker model: verify before relying on it.
    """
    model_id = _resolve(model)
    try:
        body = _build_body(model_id, prompt, system, files, effort, max_tokens)
        res = await _complete(body, ctx)
    except httpx.ConnectError:
        return f"ERROR: llama-swap not reachable at {BASE_URL} (systemctl --user status llama-swap)"
    except httpx.HTTPError as e:
        return f"ERROR: request to llama-swap failed ({type(e).__name__}: {e}); model crashed or was unloaded? journalctl --user -u llama-swap -e"
    except (ValueError, RuntimeError) as e:  # ValueError includes json.JSONDecodeError
        return f"ERROR: {e}"
    return _format(model_id, effort, res, include_reasoning)


@mcp.tool()
async def ask_panel(
    ctx: Context,
    prompt: str,
    models: list[str] | None = None,
    system: str | None = None,
    files: list[str] | None = None,
    effort: Effort = "high",
    max_tokens: int = 32768,
) -> str:
    """Ask several local models the same question, one after another, for independent opinions.

    Each model is loaded in turn (one swap per model). Use for second opinions on designs or reviews.
    """
    sections = []
    for m in models or ["reviewer", "planner"]:
        model_id = _resolve(m)
        try:
            body = _build_body(model_id, prompt, system, files, effort, max_tokens)
            res = await _complete(body, ctx)
            sections.append(f"## {m}\n\n{_format(model_id, effort, res, False)}")
        except httpx.ConnectError:
            return f"ERROR: llama-swap not reachable at {BASE_URL}"
        except httpx.HTTPError as e:
            sections.append(f"## {m}\n\nERROR: request failed ({type(e).__name__}: {e})")
        except (ValueError, RuntimeError) as e:
            sections.append(f"## {m}\n\nERROR: {e}")
    return "\n\n---\n\n".join(sections)


@mcp.tool()
async def local_status() -> str:
    """Show which local models exist (with aliases) and which one is loaded right now."""
    try:
        async with _http() as c:
            rm, rr = await c.get("/v1/models"), await c.get("/running")
    except httpx.ConnectError:
        return f"ERROR: llama-swap not reachable at {BASE_URL}"
    for r in (rm, rr):
        if r.status_code != 200:
            hint = " (check LLAMA_SWAP_API_KEY)" if r.status_code == 401 else ""
            return f"ERROR: HTTP {r.status_code} from {r.request.url.path}{hint}: {r.text[:300]}"
    models, running = rm.json(), rr.json()
    roles = "\n".join(f"  {r} -> {m}" for r, m in ROLES.items())
    ids = "\n".join(f"  {m['id']}" for m in models.get("data", []))
    return f"Roles:\n{roles}\n\nConfigured models:\n{ids}\n\nRunning:\n{json.dumps(running, indent=2)}"


@mcp.tool()
async def unload_local(model: str | None = None) -> str:
    """Unload one local model (role or id), or all of them when model is omitted, to free VRAM."""
    path = "/api/models/unload" if model is None else f"/api/models/unload/{_resolve(model)}"
    try:
        async with _http() as c:
            r = await c.post(path)
    except httpx.ConnectError:
        return f"ERROR: llama-swap not reachable at {BASE_URL}"
    return f"HTTP {r.status_code}: {r.text[:500]}"


if __name__ == "__main__":
    mcp.run(transport="stdio")
