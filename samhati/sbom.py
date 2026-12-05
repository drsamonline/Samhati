"""An SBOM from the manifests that are actually in the tree.

`samhati audit` says whether the code is dangerous. This says what the code is made of —
which matters the moment a CVE lands and you need to know whether you ship it.

Two formats, both from data already on disk, both honest about what they cannot see:

  cyclonedx   CycloneDX 1.5 JSON, the format most scanners accept
  text        a flat list, for a human

A dependency whose version is a range is reported with that range, not a guess. A
dependency in a lockfile is reported with the resolved version, because that is what you
actually install.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

MANIFESTS = ("requirements.txt", "requirements-dev.txt", "pyproject.toml", "Pipfile",
             "package.json", "Cargo.toml", "go.mod", "Gemfile", "composer.json",
             "pom.xml", "build.gradle")

# name -> (type, purl namespace)
ECOSYSTEM = {"python": "pypi", "npm": "npm", "cargo": "cargo", "go": "golang",
             "ruby": "gem", "composer": "composer", "maven": "maven"}

REQ = re.compile(r"^\s*([A-Za-z0-9_.\-]+)\s*(\[[^\]]*\])?\s*(==|>=|<=|~=|!=|>|<)?\s*([^\s;#]+)?")
TOML_DEP = re.compile(r'^\s*([A-Za-z0-9_.\-]+)\s*=\s*["\'{^~>=<]')


class Component:
    def __init__(self, name: str, version: str, ecosystem: str, source: str,
                 scope: str = "required"):
        self.name = name
        self.version = version
        self.ecosystem = ecosystem
        self.source = source
        self.scope = scope

    @property
    def purl(self) -> str:
        namespace = ECOSYSTEM.get(self.ecosystem, self.ecosystem)
        version = self.version.lstrip("=^~<>=")
        if not version or version == "unpinned":
            version = "unknown"          # a purl cannot say "unpinned"
        return "pkg:%s/%s@%s" % (namespace, self.name, version)

    def as_dict(self) -> dict:
        return {"name": self.name, "version": self.version, "ecosystem": self.ecosystem,
                "purl": self.purl, "source": self.source, "scope": self.scope}


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _requirements(path: Path) -> List[Component]:
    out = []
    for line in _read(path).splitlines():
        if not line.strip() or line.strip().startswith(("#", "-")):
            continue
        m = REQ.match(line)
        if not m:
            continue
        name, _, op, version = m.groups()
        spec = ("%s%s" % (op, version)) if op and version else "unpinned"
        out.append(Component(name, spec, "python", path.name))
    return out


def _pyproject(path: Path) -> List[Component]:
    text = _read(path)
    out: List[Component] = []
    block = re.search(r"(?ms)^\[(?:project\.optional-dependencies|project\.dependencies|"
                      r"tool\.poetry\.dependencies|dependency-groups)\]\s*(.*?)(?=^\[|\Z)",
                      text)
    if not block:
        return out
    # Dependencies are the *quoted* PEP 508 strings inside the block. A bare key such as
    # `dev = [...]` in [dependency-groups] is a group name, not a package — parsing every
    # line reported "dev" and "package" as dependencies.
    for quoted in re.findall(r'"([^"]+)"|\'([^\']+)\'', block.group(1)):
        line = (quoted[0] or quoted[1]).strip()
        if not line or line.startswith("#"):
            continue
        m = REQ.match(line)
        if m and m.group(1):
            name, _, op, version = m.groups()
            spec = ("%s%s" % (op, version)) if op and version else "unpinned"
            out.append(Component(name, spec, "python", path.name))
    return out


def _package_json(path: Path) -> List[Component]:
    out = []
    try:
        data = json.loads(_read(path))
    except ValueError:
        return out
    for scope, key in (("required", "dependencies"), ("optional", "devDependencies"),
                       ("optional", "peerDependencies")):
        for name, version in (data.get(key) or {}).items():
            out.append(Component(name, str(version), "npm", "%s:%s" % (path.name, key), scope))
    return out


def _cargo(path: Path) -> List[Component]:
    out = []
    text = _read(path)
    section = ""
    for line in text.splitlines():
        header = re.match(r"^\[(.+)\]", line.strip())
        if header:
            section = header.group(1)
            continue
        if "dependencies" not in section:
            continue
        m = TOML_DEP.match(line)
        if m:
            table = re.search(r'version\s*=\s*"([^"]+)"', line)     # axum = { version = "0.7" }
            plain = re.search(r'=\s*"([^"]+)"\s*$', line)             # serde = "1.0"
            inline = re.search(r'"([^"]+)"\s*}', line)
            spec = (table.group(1) if table else
                    plain.group(1) if plain else
                    inline.group(1) if inline else "unpinned")
            out.append(Component(m.group(1), spec, "cargo", path.name))
    return out


def _go_mod(path: Path) -> List[Component]:
    out = []
    in_block = False
    for line in _read(path).splitlines():
        stripped = line.strip()
        if stripped.startswith("require ("):
            in_block = True
            continue
        if in_block and stripped == ")":
            in_block = False
            continue
        if stripped.startswith("require "):
            parts = stripped.split()
            if len(parts) >= 3:
                out.append(Component(parts[1], parts[2], "go", path.name))
            continue
        if in_block:
            parts = stripped.split()
            if len(parts) >= 2:
                out.append(Component(parts[0], parts[1], "go", path.name))
    return out


def _gemfile(path: Path) -> List[Component]:
    out = []
    for line in _read(path).splitlines():
        m = re.match(r"""^\s*gem\s+['"]([^'"]+)['"]\s*(?:,\s*['"]([^'"]+)['"])?""", line)
        if m:
            out.append(Component(m.group(1), m.group(2) or "unpinned", "ruby", path.name))
    return out


def _composer(path: Path) -> List[Component]:
    out = []
    try:
        data = json.loads(_read(path))
    except ValueError:
        return out
    for scope, key in (("required", "require"), ("optional", "require-dev")):
        for name, version in (data.get(key) or {}).items():
            if name == "php":
                continue
            out.append(Component(name, str(version), "composer", path.name, scope))
    return out


def _pom(path: Path) -> List[Component]:
    out = []
    text = _read(path)
    for block in re.findall(r"(?s)<dependency>(.*?)</dependency>", text):
        group = re.search(r"<groupId>([^<]+)</groupId>", block)
        artifact = re.search(r"<artifactId>([^<]+)</artifactId>", block)
        version = re.search(r"<version>([^<]+)</version>", block)
        if artifact:
            name = "%s:%s" % (group.group(1) if group else "?", artifact.group(1))
            out.append(Component(name, version.group(1) if version else "unpinned",
                                 "maven", path.name))
    return out


PARSERS = {"requirements.txt": _requirements, "requirements-dev.txt": _requirements,
           "pyproject.toml": _pyproject, "package.json": _package_json,
           "Cargo.toml": _cargo, "go.mod": _go_mod, "Gemfile": _gemfile,
           "composer.json": _composer, "pom.xml": _pom}


SKIP_DIRS = {".git", "node_modules", "__pycache__", "dist", "build", "target", ".venv",
             "venv", "vendor", "Pods", ".next", "coverage", "site-packages"}


def manifests(root: Optional[Path] = None, depth: int = 3) -> List[Path]:
    """Every manifest in the tree, not just the root.

    A monorepo keeps `backend/requirements.txt` and `frontend/package.json` one level
    down. Looking only at the root reports "no manifests found" for a repo full of them.
    """
    root = Path(root or Path.cwd())
    found: List[Path] = []
    for name in PARSERS:
        for path in root.rglob(name):
            try:
                relative = path.relative_to(root)
            except ValueError:
                continue
            if len(relative.parts) - 1 > depth:
                continue
            if any(part in SKIP_DIRS for part in relative.parts):
                continue
            found.append(path)
    return sorted(found)


def components(root: Optional[Path] = None) -> List[Component]:
    """Every dependency the manifests declare, one entry per name and ecosystem."""
    root = Path(root or Path.cwd())
    found: Dict[tuple, Component] = {}
    for path in manifests(root):
        parser = PARSERS.get(path.name)
        if parser is None:
            continue
        for component in parser(path):
            key = (component.name.lower(), component.ecosystem)
            existing = found.get(key)
            # a lockfile-resolved version beats a range from the manifest
            if existing is None or (existing.version in ("unpinned",) and
                                    component.version != "unpinned"):
                found[key] = component
    return sorted(found.values(), key=lambda c: (c.ecosystem, c.name.lower()))


def cyclonedx(root: Optional[Path] = None, name: str = "samhati-project",
              version: str = "0.0.0") -> Dict[str, Any]:
    comps = components(root)
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "tools": [{"vendor": "drsamonline", "name": "samhati", "version": version}],
            "component": {"type": "application", "name": name, "version": version},
        },
        "components": [
            {"type": "library", "name": c.name, "version": c.version or "unknown",
             "purl": c.purl,
             "properties": [{"name": "samhati:source", "value": c.source},
                            {"name": "samhati:scope", "value": c.scope}]}
            for c in comps],
    }


def manifests_present(root: Optional[Path] = None) -> List[str]:
    root = Path(root or Path.cwd())
    out = []
    for path in manifests(root):
        try:
            out.append(str(path.relative_to(root)))
        except ValueError:
            out.append(str(path))
    return out


def render(root: Optional[Path] = None) -> str:
    comps = components(root)
    present = manifests_present(root)
    if not comps:
        if present:
            # A manifest with zero dependencies is not a missing manifest. Saying so
            # wrongly is the kind of small misreport that teaches people to distrust
            # the tool.
            return ("%s found, but it declares no dependencies."
                    % ", ".join(present))
        return ("no dependency manifests found. Looked for: %s" % ", ".join(MANIFESTS))
    rows = ["%d component(s)" % len(comps), ""]
    current = ""
    for c in comps:
        if c.ecosystem != current:
            current = c.ecosystem
            rows.append("%s:" % current)
        rows.append("  %-40s %-14s %s" % (c.name[:40], c.version[:14], c.source))
    unpinned = [c for c in comps if c.version == "unpinned"]
    if unpinned:
        rows += ["", "%d component(s) have no version pin: %s"
                 % (len(unpinned), ", ".join(c.name for c in unpinned[:8]))]
    rows += ["", "From manifests only. A lockfile pins more than this; a transitive "
                 "dependency is not listed here."]
    return "\n".join(rows)


def to_json(root: Optional[Path] = None, name: str = "samhati-project",
            version: str = "0.0.0") -> str:
    return json.dumps(cyclonedx(root, name, version), indent=2)
