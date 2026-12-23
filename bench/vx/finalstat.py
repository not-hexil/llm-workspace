# Final 128K score: first run, with each task cut off at 16,384 tokens replaced by its 32,768-token rerun.
import glob,json,time
B="/home/helbound/Projects/llm-workspace/bench/results/"; print(time.strftime("%T"))
def load(p):
    d=sorted(glob.glob(B+p+"/raw.jsonl")); return {r["task_id"]:r for r in map(json.loads,open(d[-1]))} if d else {}
for e in("llama","vxorig","vxtuned"):
    a=load(f"*-mini-{e}-128k"); b=load(f"*-cut32-{e}-128k"); cut=[t for t in a if a[t].get("finish")=="length"]
    f={t:b.get(t) if t in cut else a[t] for t in a}
    ok=sum(bool(r and r.get("check_ok")) for r in f.values()); left=[t[:5] for t in f if f[t] is None]
    print(f"{e:8} first {sum(bool(r.get('check_ok')) for r in a.values())}/12  final {ok}/12  rerun {len(cut)-len(left)}/{len(cut)}  pending {left}")
    for t in cut:
        r=b.get(t)
        if r: print("   ",t,"ok" if r.get("check_ok") else "FAIL",r.get("finish"),r.get("completion_tokens"),f"{r.get('wall_s') or 0:.0f}s",str(r.get("error") or "")[:60])
