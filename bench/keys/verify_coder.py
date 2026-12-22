"""Check every coder task: the stub must FAIL and the reference (keys/coder/<id>/) must PASS,
both through bench.grade_check (fresh fixture copy, hidden tests included, sandboxed).
Run: uv run python keys/verify_coder.py [task_id ...]"""
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bench  # noqa: E402

ROOT = bench.ROOT
tasks = bench.load_tasks("coder")
want = set(sys.argv[1:])


def check(t):
    chk = t["check"]
    ref_dir = ROOT / "keys/coder" / t["id"]
    ref = {f: (ref_dir / f).read_text() for f in bench.check_files(chk) if (ref_dir / f).exists()}
    stub = bench.grade_check(t, "```\n" + (ROOT / chk["fixture"] / chk["file"]).read_text() + "```")
    good = bench.grade_check(t, "", ref)
    tokens = len(bench.build_prompt(t)) // 3          # same estimate as the MCP bridge
    good["prompt_tokens"] = tokens
    if tokens > 8000:
        good["check_ok"] = False
        good["check_output"] = f"prompt too large for local context budget: ~{tokens} tokens"
    ok = (not stub["check_ok"]) and good["check_ok"]
    return t["id"], ok, stub, good


with ThreadPoolExecutor(3) as ex:
    results = list(ex.map(check, [t for t in tasks if not want or t["id"] in want]))
bad = 0
for tid, ok, stub, good in results:
    print(f"{'OK  ' if ok else 'BAD '} {tid}: stub={'pass' if stub['check_ok'] else 'fail'} ref={'pass' if good['check_ok'] else 'fail'} prompt~{good['prompt_tokens']} tok")
    if not ok:
        bad += 1
        print("   stub tail:", stub["check_output"][-600:].replace("\n", "\n   "))
        print("   ref tail:", good["check_output"][-1500:].replace("\n", "\n   "))
sys.exit(1 if bad else 0)
