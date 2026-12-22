import json,os,re,sys
R=os.path.expanduser("~/Projects/VoltaXceed/build-sm120/run/")
base=json.load(open(R+"b3-b5-base.json"))
for t in sys.argv[1:]:
    try: d=json.load(open(R+f"b3-b5-{t}.json"))
    except OSError: print(t,"no result"); continue
    log=open(R+f"b3-b5-{t}.log").read()
    w=sum(x["metrics_delta"]["vx_decode_windows_total"] for x in d); m=sum(x["metrics_delta"].get("vx_expert_misses_total",0) for x in d)
    hm=len(d)/sum(1/x["first_tok_s"] for x in d)
    v=re.search(r"experts: VRAM \d+ \([\d.]+ GB\)",log); c=re.search(r"cpu items [\d.]+",log)
    print(f"{t:8} mean {hm:6.1f} | "+" ".join(f"{x['first_tok_s']:.0f}" for x in d)+f" | ttft16k {d[6]['ttft_s']} | miss/win {m/w:.0f} | {v and v[0]} | {c and c[0]} | same text as base {sum(a['text']==b['text'] for a,b in zip(d,base))}/9")
