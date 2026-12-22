import pathlib, subprocess, sys, tempfile
src = pathlib.Path("duration.py").read_text(); tests = pathlib.Path("test_duration.py").read_text()
M = {"day is 24000 s": ("86400", "84000"), "minus only on first unit": ("return -total if m.group(1) else total", "return total - 2 * int(next(g for g in m.groups()[1:] if g)) * _UNITS[next(u for g, u in zip(m.groups()[1:], 'dhms') if g)] if m.group(1) else total"),
     "no strip": ("text.strip()", "text"), "plus allowed": ("(-)?(?=", "(-)?\\+?(?="), "bare number is seconds": ("(\\d+)s)?", "(\\d+)s?)?"),
     "inner spaces allowed": ("s = text.strip()", "s = ''.join(text.split())"), "upper case allowed": ("re.ASCII", "re.ASCII | re.I"),
     "caps at 59": ("int(n) * _UNITS[u]", "(int(n) if u == 'd' else min(int(n), 59)) * _UNITS[u]"), "empty is zero": ("    if not m:", "    if not s:\n        return 0\n    if not m:"),
     "trailing junk": ("re.fullmatch", "re.match"), "returns None": ("raise ValueError(f\"bad duration: {text!r}\")", "return None"),
     "any order": ("    m = re.fullmatch", "    s = ('-' if s.startswith('-') else '') + ''.join(sorted(re.findall(r'\\d+[dhms]', s), key=lambda p: 'dhms'.index(p[-1]))) if re.fullmatch(r'-?(\\d+[dhms])+', s) else s\n    m = re.fullmatch"),
     "minutes ignored after hours": ("\"dhms\") if n)", "\"dhms\") if n and not (u == 'm' and m.group(3)))")}
def run(code):
    with tempfile.TemporaryDirectory() as d:
        pathlib.Path(d, "duration.py").write_text(code); pathlib.Path(d, "test_duration.py").write_text(tests)
        return subprocess.run([sys.executable, "-m", "unittest", "-q", "test_duration"], cwd=d, capture_output=True, text=True, timeout=60)
r = run(src)
if r.returncode or "Ran 0 tests" in r.stderr: raise SystemExit("tests do not pass on the correct code\n" + r.stderr[-900:])
alive = []
for name, (a, b) in M.items():
    assert src.count(a) == 1, name
    if run(src.replace(a, b)).returncode == 0: alive.append(name)
if alive: raise SystemExit(f"bugs not caught ({len(alive)}/{len(M)}): {alive}")
print("PASS")
