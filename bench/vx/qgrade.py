import json,os,sys; sys.path.insert(0,"."); import bench
R=os.path.expanduser("~/Projects/VoltaXceed/build-sm120/run/")
T={t["id"]:t for c in("extraction","planner") for t in bench.load_tasks(c)}
for f in sys.argv[1:]:
    f1=[];ok=[];tok=w=0;det=[]
    for r in json.load(open(R+f+".json")):
        t=T[r["id"]]; tok+=r["gen_n"]; w+=r["wall_s"]
        if "gold" in t: g=bench.grade_extract(t,r["text"]); f1.append(g["f1"]); det.append(g["f1"])
        else: g=bench.grade_exact(t,r["text"]); ok.append(g["exact_ok"]); det.append(("ok" if g["exact_ok"] else "BAD")+":"+g["final"][:25])
    print(f"{f}: extraction mean F1 {sum(f1)/len(f1):.3f}  planner exact {sum(ok)}/{len(ok)}  {tok} tok {w:.0f}s\n   {det}")
