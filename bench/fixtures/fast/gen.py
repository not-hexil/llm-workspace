"""Deterministic generator for the fast/docs/vision fixtures. Run: python3 gen.py (from this folder).

Produces app.log, rfc-jobqueue.md, transcript.md, gitlog.txt and img/*.png (via rsvg-convert).
Planted facts are documented next to the code that plants them; tasks/fast.yaml rubrics refer to them.
"""
import random
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).parent
R = random.Random(20261219)


# ------------------------------------------------------------------ app.log (fa-01)
def gen_log() -> None:
    hosts = ["web-1", "web-2", "web-3", "web-4", "db-1"]
    paths = ["/api/v2/orders", "/api/v2/cart", "/api/v2/users/me", "/healthz", "/api/v2/search", "/api/v2/invoices"]
    t = datetime(2026, 12, 19, 0, 0, 0)
    end = datetime(2026, 12, 19, 7, 0, 0)
    lines: list[tuple[datetime, str]] = []
    while t < end:
        t += timedelta(seconds=R.randint(6, 22))
        h = R.choice(hosts[:4])
        p = R.choice(paths)
        st = R.choices([200, 200, 200, 201, 204, 304, 404], k=1)[0]
        lines.append((t, f"{h} api INFO request method={'GET' if p != '/api/v2/orders' else R.choice(['GET', 'POST'])} path={p} status={st} dur_ms={R.randint(3, 180)}"))
        if R.random() < 0.08:
            lines.append((t + timedelta(milliseconds=300), f"{h} worker INFO job done queue=emails id={R.randint(100000, 999999)} dur_ms={R.randint(40, 900)}"))
        if R.random() < 0.03:
            lines.append((t + timedelta(milliseconds=500), f"db-1 postgres INFO checkpoint complete: wrote {R.randint(200, 4000)} buffers"))

    def at(hms: str) -> datetime:
        return datetime.strptime("2026-12-19 " + hms, "%Y-%m-%d %H:%M:%S")

    # Transient: one upstream timeout at 02:05:31, retried OK at 02:05:33 (not an incident).
    lines.append((at("02:05:31"), "web-2 api ERROR upstream timeout calling payments-gw after 5000 ms (attempt 1/3) path=/api/v2/orders"))
    lines.append((at("02:05:33"), "web-2 api INFO upstream payments-gw ok (attempt 2/3) path=/api/v2/orders status=201"))
    # Incident A: worker on web-3 OOM-killed three times, 03:12:44, 03:16:02, 03:19:37; stable after restart at 03:20:05
    # with MALLOC limit lowered; queue backlog peaks at 14,250 jobs.
    for k, hms in enumerate(["03:12:44", "03:16:02", "03:19:37"]):
        pid = [4121, 4398, 4630][k]
        lines.append((at(hms), f"web-3 kernel ERROR Out of memory: Killed process {pid} (worker) total-vm:9412220kB anon-rss:7980112kB"))
        lines.append((at(hms) + timedelta(seconds=2), f"web-3 systemd WARN worker.service: Main process exited, code=killed, status=9/KILL; restarting (attempt {k + 1})"))
    lines.append((at("03:18:10"), "web-3 worker WARN queue=emails backlog=14250 jobs (threshold 5000)"))
    lines.append((at("03:20:05"), "web-3 systemd INFO worker.service started with WORKER_MAX_BATCH=200 (was 2000) by deploy-bot"))
    lines.append((at("03:41:00"), "web-3 worker INFO queue=emails backlog=310 jobs"))
    # Incident B: TLS certificate for api.internal expires 2026-12-24 08:00 UTC; warned hourly.
    for hh in range(0, 7):
        lines.append((at(f"{hh:02d}:00:00"), "web-1 api WARN tls: certificate CN=api.internal expires 2026-12-24T08:00:00Z (in 5 days); auto-renew failed: ACME challenge 403"))
    # Incident C: /var on db-1 fills: 81% 05:00 -> 89% 05:45 -> 97% 06:30 -> ENOSPC 06:41:12; postgres stops accepting writes.
    for hms, pct in [("05:00:00", 81), ("05:45:00", 89), ("06:30:00", 97)]:
        lines.append((at(hms), f"db-1 node-exporter WARN filesystem /var usage {pct}% (size 500G)"))
    lines.append((at("06:41:12"), "db-1 postgres FATAL could not write to file \"pg_wal/xlogtemp.8812\": No space left on device"))
    lines.append((at("06:41:13"), "db-1 postgres ERROR database is in read-only mode until space is freed"))
    lines.append((at("06:41:20"), "web-1 api ERROR 503 path=/api/v2/orders cause=db write failed"))
    lines.append((at("06:52:00"), "db-1 node-exporter WARN filesystem /var usage 98% (size 500G); largest dir /var/log/postgres (212G)"))

    lines.sort(key=lambda x: x[0])
    (HERE / "app.log").write_text("".join(f"{d:%Y-%m-%dT%H:%M:%S}Z {s}\n" for d, s in lines))


# ------------------------------------------------------------------ rfc-jobqueue.md (fa-02)
def gen_rfc() -> None:
    bench_rows = []
    for w in [1, 2, 4, 8, 16, 32, 64]:
        for size in [256, 1024, 4096]:
            base = 520 * w ** 0.82 / (1 + size / 16384)
            bench_rows.append(f"| {w} | {size} | {int(base * R.uniform(0.95, 1.05))} | {round(1.2 + w * 0.18 + size / 4096 * R.uniform(0.8, 1.2), 1)} | {round(3 + w * 0.42 * R.uniform(0.9, 1.1), 1)} |")
    filler_topics = [
        ("Background", "The current job system uses Redis lists with a BRPOPLPUSH-based reliable queue. It was introduced in 2021 when traffic was a tenth of today's. Since then, three classes of problems have appeared: jobs lost during Redis failover, the lack of transactional enqueue with business data, and operational load from running a separate Redis cluster per region."),
        ("Goals", "Transactional enqueue: a job is enqueued if and only if the business transaction commits. At-least-once delivery with visibility timeouts. Per-tenant fairness so one tenant cannot starve others. Operability with existing Postgres tooling (backups, PITR, monitoring)."),
        ("Non-goals", "Exactly-once processing (handlers stay idempotent). Cross-region job routing. Replacing the cron scheduler, which stays as is."),
    ]
    body = ["# RFC 0042: Move background jobs from Redis to Postgres", "",
            "Status: Accepted (2026-12-10) · Authors: Priya Natarajan, Tomás Ferreira · Reviewers: Ade Okafor, Lena Vogt", ""]
    for title, text in filler_topics:
        body += [f"## {title}", "", text, ""]
    body += ["## Load profile", "",
             "Measured over the last 90 days: average 1,100 jobs/s, peak 4,200 jobs/s (Black Friday), 95 % of payloads under 2 KiB. "
             "The target is p99 enqueue latency under 15 ms inside the business transaction, and p99 pickup latency under 250 ms.", "",
             "## Decision", "",
             "Use a `jobs` table in the existing primary Postgres cluster. Workers claim jobs with "
             "`SELECT ... FOR UPDATE SKIP LOCKED LIMIT n` ordered by `(priority, run_at)`, set `locked_until = now() + visibility`, "
             "and delete on success. Per-tenant fairness uses a round-robin over tenants with ready jobs (one claim query per tenant batch). "
             "Partition `jobs` by day of `created_at` so completed partitions can be dropped instead of vacuumed.", "",
             "## Alternatives considered", "",
             "1. **Kafka.** Rejected: no transactional enqueue with our Postgres writes without an outbox, per-job retries and delays are awkward, and it adds a new system to operate.",
             "2. **Keep Redis, add Redis Sentinel.** Rejected: failover can still lose acknowledged writes (asynchronous replication), and enqueue stays non-transactional.",
             "3. **Amazon SQS.** Rejected: data residency rules for EU tenants and no transactional enqueue.", "",
             "## Benchmarks", "",
             "Run on a db.r6g.4xlarge equivalent, 16 vCPU, with the production schema. Columns: workers, payload bytes, claimed jobs/s, p99 enqueue ms, p99 claim ms.", "",
             "| workers | payload | jobs/s | p99 enqueue ms | p99 claim ms |", "| --- | --- | --- | --- | --- |", *bench_rows, "",
             "At 64 workers and 1 KiB payloads the setup sustains roughly 9,500 jobs/s, more than twice the observed peak.", "",
             "## Rollout", "",
             "- Phase 1 (2 weeks): dual-write. Every enqueue goes to Redis and Postgres; only Redis is consumed. Compare counts daily.",
             "- Phase 2: consume 10 % of tenants from Postgres, chosen by tenant id hash, for one week.",
             "- Phase 3: all tenants on Postgres. Redis stays read-only for 30 days as a fallback, then is decommissioned.", "",
             "## Risks", "",
             "- Table bloat from high churn: mitigated by daily partitions and dropping old partitions.",
             "- Extra write load on the primary: about 6 % more WAL at peak, within current headroom.", "",
             "## Open questions", "",
             "1. How long to keep dead-lettered jobs (proposal: 14 days) and who owns replaying them.",
             "2. Whether multi-region deployments get one queue per region or route through the home region.", "",
             "## Appendix A: schema", "",
             "```sql\nCREATE TABLE jobs (\n  id bigserial,\n  tenant_id bigint NOT NULL,\n  queue text NOT NULL,\n  priority smallint NOT NULL DEFAULT 100,\n  run_at timestamptz NOT NULL DEFAULT now(),\n  locked_until timestamptz,\n  attempts int NOT NULL DEFAULT 0,\n  payload jsonb NOT NULL,\n  created_at timestamptz NOT NULL DEFAULT now(),\n  PRIMARY KEY (id, created_at)\n) PARTITION BY RANGE (created_at);\n```", ""]
    # Bulk: a review discussion log that repeats context but adds no new decisions.
    body += ["## Appendix B: review thread (verbatim)", ""]
    people = ["Ade", "Lena", "Priya", "Tomás", "Marco", "Yuki"]
    remarks = ["I re-ran the claim benchmark with autovacuum on and saw no change in p99.",
               "Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?",
               "Dropping partitions needs a lock; please test it under load.",
               "The fairness loop adds one round trip per tenant batch; fine at our tenant count.",
               "Agree with keeping handlers idempotent; exactly-once is out of scope.",
               "Dual-write comparisons should alert on a mismatch above 0.1 %.",
               "We should keep the Redis dashboards until the end of phase 3.",
               "Visibility timeout default of 5 minutes seems right for the email queue.",
               "LGTM from the database side.", "Please add the WAL estimate to the risks section (done)."]
    for i in range(140):
        body.append(f"- **{people[i % len(people)]}** ({(datetime(2026, 11, 20) + timedelta(hours=5 * i)):%Y-%m-%d %H:%M}): {R.choice(remarks)}")
    (HERE / "rfc-jobqueue.md").write_text("\n".join(body) + "\n")


# ------------------------------------------------------------------ transcript.md (fa-04)
def gen_transcript() -> None:
    small = ["Can everyone hear me?", "Yes, loud and clear.", "Sorry, I was on mute.", "Let me share my screen.",
             "Is that readable?", "Could you zoom in a bit?", "Okay, that's better.", "Give me one second.",
             "I think we covered that last week.", "Right.", "Makes sense.", "Good point.", "Let's move on.",
             "I'll keep it short.", "Any objections?", "No, sounds fine.", "Coffee break after this item?"]
    who = ["Maria (eng manager)", "Jonas", "Aiko", "Dev", "Sam"]
    script = [
        ("Maria (eng manager)", "Agenda today: the 3.2 release, the flaky CI, the on-call rotation and the customer escalation from Northwind."),
        ("Jonas", "Release 3.2 is feature-complete. The only blocker is the migration script for the billing tables."),
        ("Maria (eng manager)", "Who owns the migration script?"),
        ("Aiko", "I'll take it. I can have the migration script reviewed and merged by Wednesday the 23rd."),
        ("Maria (eng manager)", "Great, Aiko owns the billing migration, due December 23."),
        ("Dev", "On CI: the integration suite fails about one run in six. It's the Kafka container starting slowly."),
        ("Sam", "We could just retry the whole job three times."),
        ("Jonas", "I'd rather not hide flakiness with blanket retries."),
        ("Maria (eng manager)", "Agreed, no blanket retries. Dev, can you add a proper readiness check for the Kafka container?"),
        ("Dev", "Yes, I'll add the readiness check by Tuesday the 29th."),
        ("Maria (eng manager)", "On-call: Sam asked to swap the January 5 week."),
        ("Sam", "Jonas agreed to take January 5 to 11, and I take his February 2 week."),
        ("Maria (eng manager)", "Sam, please update the PagerDuty schedule today so it's not forgotten."),
        ("Sam", "Will do today."),
        ("Maria (eng manager)", "Northwind escalation: their exports time out above 50,000 rows."),
        ("Aiko", "We could stream the CSV instead of building it in memory."),
        ("Jonas", "I can prototype streaming exports, but not before the release. Say January 9."),
        ("Maria (eng manager)", "Fine. Jonas prototypes streaming exports by January 9. I'll send Northwind an update with that date by tomorrow."),
        ("Dev", "Should we also give Northwind a temporary row limit bump?"),
        ("Maria (eng manager)", "No, that would make the timeouts worse. Let's not do that."),
        ("Jonas", "Last week we said Aiko would write the release blog post. Is that still on?"),
        ("Maria (eng manager)", "Marketing is writing it now, so drop that action item for Aiko."),
        ("Maria (eng manager)", "Next meeting is Monday the 28th. Thanks all."),
    ]
    out = ["# Weekly engineering sync — 2026-12-19", "", "Attendees: Maria (eng manager), Jonas, Aiko, Dev, Sam", ""]
    for speaker, line in script:
        for _ in range(R.randint(3, 8)):
            out.append(f"**{R.choice(who)}:** {R.choice(small)}")
        out.append(f"**{speaker}:** {line}")
        if R.random() < 0.6:
            out.append(f"**{R.choice(who)}:** Just to add some context, this came up in the retro too, and the notes are in the wiki under the {R.choice(['release', 'CI', 'on-call', 'customers'])} page; nothing new there beyond what we said.")
    (HERE / "transcript.md").write_text("\n".join(out) + "\n")


# ------------------------------------------------------------------ gitlog.txt (fa-05)
def gen_gitlog() -> None:
    chores = ["chore(deps): bump serde from 1.0.{} to 1.0.{}", "ci: cache cargo registry", "chore: fix typo in comment",
              "test: add case for empty input", "refactor(core): extract helper {}", "docs: fix broken link in CONTRIBUTING",
              "style: cargo fmt", "chore(deps): bump tokio from 1.4{} to 1.4{}", "test: speed up integration suite", "build: update MSRV badge"]
    planted = [
        "feat(cli)!: rename --out to --output; --out is removed (BREAKING)",
        "feat(api)!: Client::connect now returns Result<Client, ConnectError> instead of panicking (BREAKING)",
        "fix(security): reject path traversal in archive extraction (CVE-2026-41877)",
        "feat: add --parallel N to process files concurrently (default: number of CPUs)",
        "feat(config): support TOML config at $XDG_CONFIG_HOME/logtool/config.toml",
        "fix: correct timezone handling for timestamps without offset (now treated as UTC, was local time)",
        "perf: 3x faster gzip decoding by switching to zlib-rs",
        "deprecate: --legacy-format is deprecated and will be removed in 4.0",
        "fix(windows): handle paths longer than 260 characters",
    ]
    commits = []
    for i in range(130):
        c = R.choice(chores)
        commits.append(c.format(R.randint(100, 200), R.randint(201, 220)) if "{}" in c else c)
    for k, p in enumerate(planted):
        commits.insert(7 + k * 13, p)
    t = datetime(2026, 12, 18, 17, 0)
    out = [f"Commits from v2.9.0 to v3.0.0 ({len(commits)} commits)", ""]
    for c in commits:
        h = "%07x" % R.getrandbits(28)
        out.append(f"{h} {t:%Y-%m-%d} {c}")
        t -= timedelta(hours=R.randint(2, 30))
    (HERE / "gitlog.txt").write_text("\n".join(out) + "\n")


# ------------------------------------------------------------------ images (fa-11..15)
def svg(name: str, w: int, h: int, body: str) -> None:
    src = HERE / "img" / f"{name}.svg"
    src.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" font-family="DejaVu Sans" font-size="14">'
                   f'<rect width="100%" height="100%" fill="#ffffff"/>{body}</svg>')
    subprocess.run(["rsvg-convert", "-o", str(HERE / "img" / f"{name}.png"), str(src)], check=True)
    src.unlink()


def gen_images() -> None:
    # fa-11: horizontal bar chart, p99 latency per service. Highest: checkout at 412 ms.
    data = [("auth", 88), ("catalog", 143), ("checkout", 412), ("search", 296), ("profile", 121), ("notify", 57)]
    b = ['<text x="20" y="30" font-size="18" font-weight="bold">p99 latency by service (ms), 2026-12-18</text>']
    for i, (n, v) in enumerate(data):
        y = 60 + i * 44
        b.append(f'<text x="20" y="{y + 20}">{n}</text><rect x="110" y="{y + 4}" width="{v * 1.6}" height="24" fill="#4a78b5"/>'
                 f'<text x="{116 + v * 1.6}" y="{y + 21}">{v}</text>')
    svg("fa-11-latency", 860, 340, "".join(b))

    # fa-12: architecture diagram. Writes go gateway -> orders-svc -> postgres-primary; reads -> read-replica via cache.
    def box(x, y, w, t):
        return f'<rect x="{x}" y="{y}" width="{w}" height="44" rx="6" fill="#eef2f7" stroke="#334"/><text x="{x + 10}" y="{y + 27}">{t}</text>'

    def arrow(x1, y1, x2, y2, t, dy=-6):
        return (f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#334" stroke-width="2" marker-end="url(#a)"/>'
                f'<text x="{(x1 + x2) / 2 - 20}" y="{(y1 + y2) / 2 + dy}" font-size="12" fill="#a33">{t}</text>')
    d = ('<defs><marker id="a" markerWidth="10" markerHeight="8" refX="9" refY="4" orient="auto"><path d="M0,0 L10,4 L0,8 z" fill="#334"/></marker></defs>'
         + box(20, 150, 120, "clients") + box(200, 150, 140, "api-gateway") + box(420, 60, 140, "orders-svc")
         + box(420, 240, 140, "query-svc") + box(640, 60, 170, "postgres-primary") + box(640, 240, 120, "redis-cache")
         + box(640, 330, 170, "postgres-replica")
         + arrow(140, 172, 198, 172, "HTTPS") + arrow(340, 160, 418, 90, "writes") + arrow(340, 186, 418, 258, "reads", 18)
         + arrow(560, 82, 638, 82, "SQL") + arrow(560, 262, 638, 262, "get/set") + arrow(560, 278, 638, 350, "on miss", 18)
         + '<line x1="790" y1="104" x2="790" y2="328" stroke="#334" stroke-width="2" marker-end="url(#a)"/><text x="800" y="220" font-size="12" fill="#a33">streaming</text><text x="800" y="236" font-size="12" fill="#a33">replication</text>'
         + '<text x="20" y="30" font-size="18" font-weight="bold">Order service architecture</text>')
    svg("fa-12-arch", 900, 400, d)

    # fa-13: terminal with a rustc error at src/parser.rs line 118.
    term = ["$ cargo build", "   Compiling logtool v3.0.0 (/work/logtool)", "warning: unused variable: `idx`",
            "  --> src/scan.rs:42:9", "   |", "42 |     let idx = 0;", "   |         ^^^ help: prefix it with an underscore: `_idx`", "",
            "error[E0502]: cannot borrow `self.buf` as mutable because it is also borrowed as immutable",
            "   --> src/parser.rs:118:13", "    |", "117 |         let head = &self.buf[..4];",
            "    |                     -------- immutable borrow occurs here", "118 |             self.buf.clear();",
            "    |             ^^^^^^^^^^^^^^^^ mutable borrow occurs here", "119 |         parse_header(head)?;",
            "    |                      ---- immutable borrow later used here", "",
            "error: could not compile `logtool` (bin \"logtool\") due to 1 previous error; 1 warning emitted"]
    t = "".join(f'<text x="16" y="{32 + i * 20}" xml:space="preserve" fill="#e6e6e6" font-family="DejaVu Sans Mono" font-size="14">'
                f'{s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")}</text>' for i, s in enumerate(term))
    svg("fa-13-terminal", 900, 420, '<rect width="100%" height="100%" fill="#1e1e1e"/>' + t)

    # fa-14: inventory table. eu-west servers with RAM > 64 GB: eu-w-02 (128), eu-w-05 (96), eu-w-07 (256) -> 3.
    rows = [("us-e-01", "us-east", 64, 16), ("eu-w-01", "eu-west", 64, 16), ("eu-w-02", "eu-west", 128, 32),
            ("ap-s-01", "ap-south", 128, 32), ("eu-w-03", "eu-west", 32, 8), ("us-e-02", "us-east", 256, 64),
            ("eu-w-04", "eu-west", 64, 24), ("eu-w-05", "eu-west", 96, 24), ("ap-s-02", "ap-south", 64, 16),
            ("eu-w-06", "eu-west", 48, 12), ("eu-w-07", "eu-west", 256, 64), ("us-e-03", "us-east", 96, 24)]
    tb = ['<text x="20" y="30" font-size="18" font-weight="bold">Server inventory</text>']
    cols = [20, 160, 300, 420]
    for j, hname in enumerate(["host", "region", "RAM (GB)", "vCPU"]):
        tb.append(f'<text x="{cols[j]}" y="64" font-weight="bold">{hname}</text>')
    for i, r in enumerate(rows):
        y = 92 + i * 26
        if i % 2 == 0:
            tb.append(f'<rect x="12" y="{y - 18}" width="500" height="26" fill="#f2f4f7"/>')
        for j, v in enumerate(r):
            tb.append(f'<text x="{cols[j]}" y="{y}">{v}</text>')
    svg("fa-14-inventory", 540, 420, "".join(tb))

    # fa-15: memory line chart, sawtooth growth, restart (drop to baseline) at hour 14.
    pts, mem = [], 1.2
    for hr in range(25):
        if hr == 14:
            mem = 1.2
        pts.append((hr, mem))
        mem += 0.45
    X = lambda hr: 70 + hr * 30
    Y = lambda g: 330 - g * 40
    lc = ['<text x="20" y="30" font-size="18" font-weight="bold">worker RSS (GiB) over 24 h</text>',
          '<line x1="70" y1="330" x2="800" y2="330" stroke="#333"/><line x1="70" y1="50" x2="70" y2="330" stroke="#333"/>']
    for hr in range(0, 25, 2):
        lc.append(f'<line x1="{X(hr)}" y1="330" x2="{X(hr)}" y2="335" stroke="#333"/><text x="{X(hr) - 6}" y="352" font-size="12">{hr}</text>')
    for g in range(0, 8):
        lc.append(f'<text x="40" y="{Y(g) + 4}" font-size="12">{g}</text><line x1="70" y1="{Y(g)}" x2="800" y2="{Y(g)}" stroke="#eee"/>')
    lc.append('<polyline fill="none" stroke="#c0392b" stroke-width="2.5" points="' + " ".join(f"{X(h)},{Y(m)}" for h, m in pts) + '"/>')
    lc.append('<text x="380" y="380" font-size="13">hour of day</text>')
    svg("fa-15-memory", 840, 400, "".join(lc))


if __name__ == "__main__":
    gen_log(); gen_rfc(); gen_transcript(); gen_gitlog(); gen_images()
