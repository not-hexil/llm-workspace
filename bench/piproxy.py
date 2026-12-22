"""Host-side gate between a sandboxed Pi and llama-swap.

Pi runs inside bwrap with no network. Its only way out is a unix socket bound into the
sandbox (socat bridges 127.0.0.1:8080 inside the sandbox to it). This proxy, on the host:
  - allows only POST /v1/chat/completions and GET /v1/models, and only for one model id;
  - adds the llama-swap API key, so the sandbox never sees it;
  - sets chat_template_kwargs for the category's effort (same mapping as single-shot runs),
    clamps max_tokens and turns on usage reporting;
  - logs usage, timings and finish_reason of every call to a JSONL file.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

from aiohttp import ClientConnectionResetError, ClientSession, ClientTimeout, web


class PiProxy:
    def __init__(self, sock: Path, upstream: str, api_key: str, model: str,
                 template_kwargs: dict | None, max_tokens: int, log: Path):
        self.sock, self.upstream, self.key = sock, upstream.rstrip("/"), api_key
        self.model, self.kwargs, self.max_tokens, self.log = model, template_kwargs, max_tokens, log
        self._loop: asyncio.AbstractEventLoop | None = None
        self._runner: web.AppRunner | None = None
        self._ready = threading.Event()

    # ------------------------------------------------------------ handlers
    async def models(self, _req: web.Request) -> web.Response:
        return web.json_response({"object": "list", "data": [{"id": self.model, "object": "model"}]})

    async def chat(self, req: web.Request) -> web.StreamResponse:
        try:
            body = await req.json()
        except json.JSONDecodeError:
            return web.json_response({"error": "bad json"}, status=400)
        if body.get("model") != self.model:
            return web.json_response({"error": f"model must be {self.model}"}, status=403)
        if self.kwargs is not None:
            body["chat_template_kwargs"] = {**body.get("chat_template_kwargs", {}), **self.kwargs}
        for field in ("max_tokens", "max_completion_tokens"):
            if field in body:
                body[field] = min(int(body[field]), self.max_tokens)
        if "max_tokens" not in body and "max_completion_tokens" not in body:
            body["max_tokens"] = self.max_tokens
        stream = bool(body.get("stream"))
        if stream:
            body["stream_options"] = {"include_usage": True}
        rec = {"t": time.time(), "stream": stream, "n_msgs": len(body.get("messages", []))}
        t0 = time.monotonic()
        headers = {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}
        async with ClientSession(timeout=ClientTimeout(total=None, sock_read=900)) as s:
            async with s.post(f"{self.upstream}/v1/chat/completions", json=body, headers=headers) as up:
                if not stream or up.status != 200:
                    data = await up.read()
                    rec |= {"status": up.status}
                    try:
                        j = json.loads(data)
                        rec |= self._stats(j.get("usage") or {}, j.get("timings") or {},
                                           (j.get("choices") or [{}])[0].get("finish_reason"))
                    except (json.JSONDecodeError, AttributeError, IndexError):
                        pass
                    self._write(rec | {"wall_s": time.monotonic() - t0})
                    return web.Response(body=data, status=up.status, content_type="application/json")
                resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream",
                                                               "Cache-Control": "no-cache"})
                await resp.prepare(req)
                usage, timings, finish, buf, client_gone = {}, {}, None, b"", False
                async for chunk in up.content.iter_any():
                    if not client_gone:
                        try:
                            await resp.write(chunk)
                        except (ConnectionResetError, ClientConnectionResetError):
                            client_gone = True      # Pi hung up after the final chunk; keep reading usage
                    buf += chunk
                    *lines, buf = buf.split(b"\n")
                    for line in lines:
                        if not line.startswith(b"data: ") or line.strip() == b"data: [DONE]":
                            continue
                        try:
                            j = json.loads(line[6:])
                        except json.JSONDecodeError:
                            continue
                        usage = j.get("usage") or usage
                        timings = j.get("timings") or timings
                        for ch in j.get("choices") or []:
                            finish = ch.get("finish_reason") or finish
                if not client_gone:
                    try:
                        await resp.write_eof()
                    except (ConnectionResetError, ClientConnectionResetError):
                        client_gone = True
                self._write(rec | {"status": 200, "wall_s": time.monotonic() - t0, "client_gone": client_gone} |
                            self._stats(usage, timings, finish))
                return resp

    async def deny(self, req: web.Request) -> web.Response:
        self._write({"t": time.time(), "denied": f"{req.method} {req.path}"})
        return web.json_response({"error": "not allowed"}, status=403)

    @staticmethod
    def _stats(usage: dict, timings: dict, finish) -> dict:
        return {"prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
                "prompt_tok_s": timings.get("prompt_per_second"), "gen_tok_s": timings.get("predicted_per_second"),
                "finish": finish}

    def _write(self, rec: dict) -> None:
        with self.log.open("a") as f:
            f.write(json.dumps(rec) + "\n")

    # ------------------------------------------------------------ lifecycle
    def _serve(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        app = web.Application(client_max_size=64 * 1024 * 1024)
        app.router.add_get("/v1/models", self.models)
        app.router.add_post("/v1/chat/completions", self.chat)
        app.router.add_route("*", "/{tail:.*}", self.deny)
        self._runner = web.AppRunner(app, access_log=None)
        self._loop.run_until_complete(self._runner.setup())
        self.sock.unlink(missing_ok=True)
        self._loop.run_until_complete(web.UnixSite(self._runner, str(self.sock)).start())
        self.sock.chmod(0o600)
        self._ready.set()
        self._loop.run_forever()

    def __enter__(self) -> "PiProxy":
        threading.Thread(target=self._serve, daemon=True).start()
        if not self._ready.wait(10):
            raise RuntimeError("pi proxy did not start")
        return self

    def __exit__(self, *exc) -> None:
        if self._loop and self._runner:
            try:
                # A request still open after a deadline kill can stall cleanup; never let that end the run.
                asyncio.run_coroutine_threadsafe(self._runner.cleanup(), self._loop).result(10)
            except Exception as e:
                print(f"pi proxy cleanup did not finish: {type(e).__name__}", flush=True)
            self._loop.call_soon_threadsafe(self._loop.stop)
        self.sock.unlink(missing_ok=True)
