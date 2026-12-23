import glob,json,subprocess,time
B="/home/helbound/Projects/llm-workspace/bench/results/"; print(time.strftime("%T")); T={}
N=[f"{e}-{k}" for k in("128k","64k") for e in("llama","vxorig","vxtuned")]
for n in N:
    d=sorted(glob.glob(B+f"*-mini-{n}/raw.jsonl"))
    rs=[json.loads(l) for l in open(d[-1])] if d else []
    T[n]={r["task_id"]:r for r in rs}
    if rs:
        tok=sum(r.get("completion_tokens") or 0 for r in rs); gen=sum((r.get("completion_tokens") or 0)/r["gen_tok_s"] for r in rs if r.get("gen_tok_s"))
        print(f"{n:13} {len(rs):2}/12 done  pass {sum(bool(r.get('check_ok')) for r in rs)}  tokens {tok}  time {sum(r.get('wall_s') or 0 for r in rs):.0f}s  avg {tok/gen if gen else 0:.0f} tok/s  not-stop {[r['task_id'][:5]+':'+str(r.get('finish')) for r in rs if r.get('finish')!='stop']}")
ids=sorted({t for v in T.values() for t in v})
for t in ids: print(f"{t:18}"+" ".join(f"{n}:{'ok' if T[n][t].get('check_ok') else 'FAIL'}/{T[n][t].get('completion_tokens')}/{T[n][t].get('wall_s') or 0:.0f}s" for n in N if t in T[n]))
