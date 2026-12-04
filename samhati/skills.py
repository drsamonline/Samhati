"""Agent Skills, loaded the way the standard says.

A skill is a directory holding `SKILL.md` with YAML frontmatter:

    ---
    name: pdf-tools
    description: Fill and split PDFs. Use when the user mentions a PDF.
    license: MIT
    allowed-tools: read_file run_shell
    ---
    # Instructions
    ...

Progressive disclosure, exactly as the format intends: the *index* (name +
description) goes into the system prompt, and the body is only read when the
model asks for that skill. A thousand skills therefore cost a thousand lines,
not a thousand documents.

Discovery order: $SAMHATI_SKILLS, ./.samhati/skills, ./skills, ~/.samhati/skills,
and any extra dirs in config.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional

FRONT = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.S)


def _parse_frontmatter(text: str) -> Dict[str, object]:
    """A tolerant frontmatter reader: flat `key: value` only, which is all the
    spec needs. No YAML dependency."""
    m = FRONT.match(text or "")
    if not m:
        return {"__body__": text or ""}
    head, body = m.group(1), m.group(2)
    meta: Dict[str, object] = {}
    for line in head.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if v.startswith("[") and v.endswith("]"):
            meta[k] = [x.strip().strip('"').strip("'") for x in v[1:-1].split(",") if x.strip()]
        else:
            meta[k] = v
    meta["__body__"] = body
    return meta


class Skill:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.dir = self.path.parent
        self.meta = _parse_frontmatter(self.path.read_text(encoding="utf-8", errors="replace"))
        self.name = str(self.meta.get("name") or self.dir.name)
        self.description = str(self.meta.get("description") or "")
        self.license = str(self.meta.get("license") or "")
        self.allowed_tools = self.meta.get("allowed-tools") or self.meta.get("allowed_tools") or []
        self.body = str(self.meta.get("__body__") or "")

    def as_dict(self) -> Dict[str, object]:
        return {"name": self.name, "description": self.description,
                "path": str(self.path), "license": self.license}


class SkillLibrary:
    def __init__(self, dirs: Optional[List[Path]] = None):
        self.dirs = [Path(d) for d in (dirs or []) if d]
        self.skills: Dict[str, Skill] = {}
        self.reload()

    @staticmethod
    def default_dirs(extra: Optional[List[str]] = None) -> List[Path]:
        out: List[Path] = []
        env = os.environ.get("SAMHATI_SKILLS")
        if env:
            out.extend(Path(p) for p in env.split(os.pathsep) if p)
        out.append(Path.cwd() / ".samhati" / "skills")
        out.append(Path.cwd() / "skills")
        out.append(Path.home() / ".samhati" / "skills")
        # the skills that ship with the package, so a pip install has them too
        out.append(Path(__file__).resolve().parent / "data" / "skills")
        out.extend(Path(p) for p in (extra or []))
        return out

    def reload(self) -> "SkillLibrary":
        self.skills = {}
        for d in self.dirs:
            if not d.is_dir():
                continue
            for child in sorted(d.iterdir()):
                f = child / "SKILL.md" if child.is_dir() else (child if child.name == "SKILL.md" else None)
                if not f or not f.is_file():
                    continue
                try:
                    skill = Skill(f)
                except OSError:
                    continue
                self.skills.setdefault(skill.name, skill)
        return self

    def index(self, limit: int = 40) -> str:
        if not self.skills:
            return ""
        rows = []
        for s in list(self.skills.values())[:limit]:
            desc = (s.description or "").strip().split("\n")[0][:160]
            rows.append("- %s: %s" % (s.name, desc))
        if len(self.skills) > limit:
            rows.append("(%d skills installed; %d shown. Use search_skills to find the rest.)"
                        % (len(self.skills), limit))
        return "\n".join(rows)

    def load(self, name: str) -> Optional[Skill]:
        if name in self.skills:
            return self.skills[name]
        low = name.lower()
        for k, v in self.skills.items():
            if k.lower() == low:
                return v
        return None

    def files(self, name: str) -> List[str]:
        skill = self.load(name)
        if not skill:
            return []
        return sorted(str(p.relative_to(skill.dir)) for p in skill.dir.rglob("*")
                      if p.is_file() and p.name != "SKILL.md")[:50]


# ---------------------------------------------------------------------------
# The catalogue: 1,600+ skills, indexed but not loaded.
#
# Dumping every installed skill's description into a system prompt costs more
# context than most tasks need. The catalogue is therefore searched on demand:
# `search_skills("pdf")` returns the dozen that fit, and `load_skill` reads the
# one that wins. That is progressive disclosure taken seriously.
# ---------------------------------------------------------------------------
class Catalogue:
    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else self._default_path()
        self.rows: List[dict] = []
        self.count = 0
        self.load()

    def _default_path(self) -> Path:
        """Beside the package (so a pip install has it), else the repo root."""
        here = Path(__file__).resolve().parent
        for cand in (here / "data" / "index.json",
                     here.parent / "skills" / "index.json",
                     Path.home() / ".samhati" / "skills" / "index.json"):
            if cand.is_file():
                return cand
        return here / "data" / "index.json"

    def load(self) -> "Catalogue":
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self
        self.rows = data.get("skills") or []
        self.count = int(data.get("count") or len(self.rows))
        return self

    def search(self, query: str, k: int = 10) -> List[dict]:
        terms = [t for t in re.split(r"[^a-z0-9]+", (query or "").lower()) if len(t) > 1]
        if not terms:
            return []
        scored = []
        for row in self.rows:
            hay = " ".join([str(row.get("id", "")), str(row.get("name", "")),
                            str(row.get("category", "")), str(row.get("description", "")),
                            " ".join(row.get("tags") or [])]).lower()
            score = sum(3 if t in str(row.get("name", "")).lower() else 1 for t in terms if t in hay)
            if score:
                scored.append((score, row))
        scored.sort(key=lambda kv: -kv[0])
        return [r for _, r in scored[:k]]
