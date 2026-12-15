import subprocess, sys, os, tempfile
d = tempfile.mkdtemp()
subprocess.check_call([sys.executable, "samples/make_sample.py", f"{d}/s.dxf"])
from setsubi_draw import engine
r = engine.run(f"{d}/s.dxf")
assert len(r.plan.rooms) == 11, len(r.plan.rooms)
assert {"CW", "HW", "D", "V", "R", "OA", "EA", "SP"} <= set(r.routes)
assert not [w for w in r.warnings if "経路" in w]
print("OK", len(r.plan.rooms), "rooms")
