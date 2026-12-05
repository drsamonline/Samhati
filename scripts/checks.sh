#!/usr/bin/env bash
# The invariant checks that CI runs, runnable locally.
#
# These used to live only in ci.yml, which meant a tag could be cut before anything
# exercised them. `scripts/release.sh` calls this, so a release is gated on the same
# checks the pull request is.
set -euo pipefail
cd "$(dirname "$0")/.."
PY_BIN="${PYTHON:-python3}"

say() { printf '  %s\n' "$*"; }

echo "checks:"

"$PY_BIN" scripts/stdlib_only.py | sed 's/^/  /' 

"$PY_BIN" -m samhati audit --min-severity high | grep -q "0 high" \
  && say "audit: clean in source"
"$PY_BIN" -m samhati perf --min-severity high | grep -qE "0 high|no performance smells" \
  && say "perf: no high smells"
"$PY_BIN" -m samhati eval | grep -q "8/8 passed" \
  && say "evals: 8/8"

"$PY_BIN" - <<'PY'
from samhati import codemode
cases = [("import os", "no imports"), ("def f(): pass", "no function definitions"),
         ("class X: pass", "no classes"), ('x = "a"; print(x.__class__)', "private"),
         ("while True: pass", "budget")]
for program, expected in cases:
    r = codemode.run(program, {}, {"max_steps": 300})
    assert not r["ok"], program
    assert expected in r["error"], (program, r["error"])
ok = codemode.run('print(sorted(["b", "a"]))', {})
assert ok["ok"] and ok["output"] == "['a', 'b']", ok
assert not (codemode.ALLOWED_NODES & set(codemode.REFUSED_NODES))
print("  code mode: 5 refusals, 1 success")
PY

D=$(mktemp -d); trap 'rm -rf "$D"' EXIT
(
  cd "$D"
  export PYTHONPATH="$OLDPWD"
  git init -q . && git config user.email t@t && git config user.name t
  "$PY_BIN" -c "open('a.py','w').write('k = \"AKIA' + 'IOSFODNN7EXAMPLE\"')"
  git add -A && git commit -qm one
  "$PY_BIN" -c "open('a.py','w').write('k = 1')"
  git commit -qam two
  "$PY_BIN" -m samhati history --json > h.json
  "$PY_BIN" -c "
import json
hits = json.load(open('h.json'))
assert hits, 'a deleted secret was not found'
assert 'IOSFODNN7EXAMPLE' not in json.dumps(hits), 'the secret was printed'
print('  history: found a deleted secret, printed none of it')"

  printf 'requests==2.31.0\nflask\n' > requirements.txt
  "$PY_BIN" -m samhati sbom --json | "$PY_BIN" -c "
import json, sys
bom = json.load(sys.stdin)
assert bom['bomFormat'] == 'CycloneDX'
assert any(c['purl'] == 'pkg:pypi/requests@2.31.0' for c in bom['components'])
print('  sbom:', len(bom['components']), 'components')"

  # acknowledge, then prove a new finding still shouts
  "$PY_BIN" -m samhati history --acknowledge > /dev/null
  "$PY_BIN" -m samhati history | grep -q "no new secrets" \
    && say "history: an acknowledged finding stops shouting"
  "$PY_BIN" -c "open('b.py','w').write('t = \"ghp_' + 'abcdefghijklmnopqrstuvwxyz0123\"')"
  git add -A && git commit -qm three
  "$PY_BIN" -m samhati history | grep -q "new secret" \
    && say "history: a new finding still shouts"

  "$PY_BIN" -m samhati plugins new demo > /dev/null
  "$PY_BIN" -m samhati plugins | grep -q disabled && say "plugins: disabled until enabled"
  "$PY_BIN" -m samhati plugins check demo | grep -q "would register" \
    && say "plugins: inspected without importing"
)

"$PY_BIN" -m samhati doctor --json --no-probe > /dev/null && say "doctor: runs with no key"

# text read or written without an encoding is cp1252 on Windows, and a README with an
# em dash then fails to decode. This is a product-code rule, not a test-fixture rule.
"$PY_BIN" - <<'PY3'
import ast, pathlib, sys
bad = []
for path in sorted(pathlib.Path("samhati").rglob("*.py")):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = getattr(func, "attr", None) or getattr(func, "id", None)
        if name not in ("read_text", "write_text"):
            continue
        if any(kw.arg == "encoding" for kw in node.keywords):
            continue
        bad.append("%s:%d %s()" % (path, node.lineno, name))
if bad:
    print("  text I/O without an encoding:\n    " + "\n    ".join(bad))
    sys.exit(1)
print("  text I/O: every read and write names its encoding")
PY3

# a live eval must refuse to spend money without a cap
"$PY_BIN" - <<'PY2'
from samhati import eval_live
r = eval_live.preflight({"provider": "openai", "providers": {"openai": {
    "kind": "openai", "base_url": "http://127.0.0.1:9/v1", "api_key": "x",
    "model": "gpt-4o-mini"}}}, None, None, None, False)
assert not r["ok"] and "--max-cost" in r["error"], r
print("  live eval: refuses to run without a cost cap")
PY2

# pixel fidelity needs a browser and Pillow; both are optional, so report rather than fail
"$PY_BIN" - <<'PY2'
from samhati import pixels
info = pixels.available()
if info["ok"]:
    print("  pixels: available (%s + Pillow)" % info["browser"].rsplit("/", 1)[-1])
else:
    print("  pixels: unavailable here — %s"
          % ", ".join(m["what"] for m in info["missing"]))
PY2
"$PY_BIN" -m samhati --version | sed 's/^/  /'
echo "all checks passed"
