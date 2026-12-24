"""Every test in parallel parts, from the repo folder: python tests/run_parallel.py [parts]"""
import glob, os, subprocess, sys, tempfile, time, unittest
logs = tempfile.mkdtemp()
os.environ["PYTHONPATH"]="tests"; sys.path.insert(0,"tests"); sys.path.insert(0,".")
def flat(s):
    for t in s:
        if isinstance(t,unittest.TestSuite): yield from flat(t)
        else: yield t.id()
ids=[]
for f in sorted(glob.glob("tests/test_*.py")): ids+=flat(unittest.defaultTestLoader.loadTestsFromName(os.path.basename(f)[:-3]))
n=int(sys.argv[1]) if len(sys.argv)>1 else 8
slow=("test_vod","test_planner","test_exact","test_live_frames","test_value_model","test_ocr")
# Tests of speed run by themselves, once the others are done.
timed=[i for i in ids if i.endswith("_quickly")]
groups={}
for i in ids:
    if i in timed: continue
    m,c,_=i.split(".",2); groups.setdefault((m,c) if not m.startswith(slow) else i,[]).append(i)
parts=[[] for _ in range(n)]
for k,g in enumerate(sorted(groups.values(),key=lambda g:(not g[0].startswith(slow),g[0]))): parts[k%n]+=g
def start(i,x):
    p=subprocess.Popen([sys.executable,"-c","import sys,unittest;unittest.main(module=None,argv=['x']+sys.stdin.read().split())"],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=open(os.path.join(logs,f"part{i}.log"),"w",encoding="utf-8"),text=True)
    p.stdin.write(" ".join(x)); p.stdin.close(); return p
t=time.time(); ps=[start(i,x) for i,x in enumerate(parts)]
bad=sum(p.wait()!=0 for p in ps)
if timed: bad+=start(n,timed).wait()!=0; n+=1
print(len(ids),"tests,",bad,"parts failed,",round(time.time()-t),"s")
for i in range(n):
    x=open(os.path.join(logs,f"part{i}.log"),encoding="utf-8").read(); print(x.strip().splitlines()[-1], "\n".join(l for l in x.splitlines() if l.startswith(("FAIL:","ERROR:"))))
sys.exit(bad)
