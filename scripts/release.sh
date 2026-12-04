#!/usr/bin/env bash
# Cut a release: bump, verify, tag, push. The tag is what triggers .github/workflows/publish.yml.
#
#   ./scripts/release.sh 0.6.0
#
# Refuses on a dirty tree, a failing suite, a missing changelog entry, or a tag that
# already exists. A published version can never be reused, so every check runs first.
set -euo pipefail
cd "$(dirname "$0")/.."

version="${1:-}"
if [ -z "$version" ]; then
  echo "usage: scripts/release.sh X.Y.Z" >&2
  exit 2
fi
if ! printf '%s' "$version" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$'; then
  echo "version must look like 1.2.3, not '$version'" >&2
  exit 2
fi

echo "== clean tree"
if [ -n "$(git status --porcelain)" ]; then
  git status --short
  echo "commit or stash first" >&2
  exit 1
fi

echo "== tag does not exist"
if git rev-parse -q --verify "refs/tags/v$version" >/dev/null; then
  echo "tag v$version already exists — versions are permanent, pick another" >&2
  exit 1
fi

echo "== changelog has an entry"
if ! grep -q "## $version" CHANGELOG.md; then
  echo "CHANGELOG.md has no '## $version' section — write it first" >&2
  exit 1
fi

echo "== tests"
python3 -m unittest discover -s tests

echo "== self-audit"
python3 -m samhati audit --min-severity high --json | python3 -c "
import json, sys
from samhati.audit import FIXTURE
bad = [f for f in json.load(sys.stdin) if not FIXTURE.search(f['file'])]
if bad:
    raise SystemExit('security findings in source: %s' % bad)
print('no security findings in source')"

echo "== version files"
python3 - "$version" <<'PY'
import pathlib, re, sys
v = sys.argv[1]
edits = [("samhati/__init__.py", r'__version__ = "[^"]+"', '__version__ = "%s"'),
         ("pyproject.toml", r'^version = "[^"]+"', 'version = "%s"')]
for path, pattern, template in edits:
    p = pathlib.Path(path)
    text, count = re.subn(pattern, template % v, p.read_text(), count=1, flags=re.M)
    if count != 1:
        raise SystemExit("could not bump %s" % path)
    p.write_text(text)
    print("bumped", path, "->", v)
PY

git add -A
git commit -m "release $version"
git tag -a "v$version" -m "samhati $version"
git push origin main
git push origin "v$version"

echo
echo "tagged v$version and pushed. The publish workflow is running:"
echo "  gh run list --repo drsamonline/Samhati --workflow publish.yml --limit 3"
echo
echo "If no PYPI_TOKEN secret exists it uses Trusted Publishing, which needs a"
echo "publisher configured at https://pypi.org/manage/project/samhati/settings/publishing/"
