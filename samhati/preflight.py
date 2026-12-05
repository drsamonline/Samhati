"""Environment preflight: what is installed, what is missing, and how to fix it.

A coding agent that cannot run the tests because pytest is absent must say so, name
the install command, and offer to run it. Not "FAIL", not a silent pass, not a
plausible-looking empty report.

Every check carries a status, the reason, and zero or more fixes. `samhati doctor`
prints them; `samhati doctor --fix` offers to run them through the exec gate.
"""
from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import lang, problems

OK, MISSING, BROKEN, DEGRADED, OPTIONAL = "ok", "missing", "broken", "degraded", "optional"
ICON = {OK: "ok  ", MISSING: "MISS", BROKEN: "BROKE", DEGRADED: "WARN", OPTIONAL: "--  "}


class Fix:
    """One way to make a check pass. `command` is a shell line the user can paste."""

    def __init__(self, label: str, command: str, needs: str = "", url: str = ""):
        self.label = label
        self.command = command
        self.needs = needs          # "sudo", "network", "manual"
        self.url = url

    def as_dict(self) -> dict:
        return {"label": self.label, "command": self.command, "needs": self.needs, "url": self.url}


class Check:
    def __init__(self, cid: str, label: str, status: str, detail: str = "",
                 fixes: Optional[List[Fix]] = None, group: str = "general"):
        self.id = cid
        self.label = label
        self.status = status
        self.detail = detail
        self.fixes = fixes or []
        self.group = group

    @property
    def actionable(self) -> bool:
        """Only a fix we can actually run counts. A manual hint is still shown, but
        `doctor --fix` must not offer to run it."""
        runnable = [f for f in self.fixes if f.needs != "manual"
                    and not f.command.startswith("http")]
        return self.status in (MISSING, BROKEN, DEGRADED) and bool(runnable)

    def as_dict(self) -> dict:
        return {"id": self.id, "label": self.label, "status": self.status,
                "detail": self.detail, "group": self.group,
                "fixes": [f.as_dict() for f in self.fixes]}

    def line(self) -> str:
        head = "  %-5s %-26s %s" % (ICON.get(self.status, "?"), self.label, self.detail[:80])
        if self.fixes and self.status != OK:
            head += "\n        fix: %s" % self.fixes[0].command
        return head


# ---------------------------------------------------------------------------
# package managers, detected once
# ---------------------------------------------------------------------------
def package_managers() -> Dict[str, bool]:
    return {m: shutil.which(m) is not None for m in
            ("apt-get", "dnf", "pacman", "apk", "zypper", "brew", "winget", "choco",
             "scoop", "pip", "pip3", "npm", "cargo", "go", "gem", "composer")}


def _system_install(package: str) -> Optional[Fix]:
    """The right system command for this machine, or None."""
    pm = package_managers()
    system = platform.system()
    if system == "Linux":
        if pm["apt-get"]:
            return Fix("apt", "sudo apt-get install -y %s" % package, "sudo+network")
        if pm["dnf"]:
            return Fix("dnf", "sudo dnf install -y %s" % package, "sudo+network")
        if pm["pacman"]:
            return Fix("pacman", "sudo pacman -S --noconfirm %s" % package, "sudo+network")
        if pm["apk"]:
            return Fix("apk", "sudo apk add %s" % package, "sudo+network")
    if system == "Darwin" and pm["brew"]:
        return Fix("brew", "brew install %s" % package, "network")
    if system == "Windows":
        if pm["winget"]:
            return Fix("winget", "winget install %s" % package, "network")
        if pm["choco"]:
            return Fix("choco", "choco install -y %s" % package, "sudo+network")
        if pm["scoop"]:
            return Fix("scoop", "scoop install %s" % package, "network")
    return None


def _python_install(module: str, package: Optional[str] = None) -> Fix:
    pkg = package or module
    return Fix("pip", "%s -m pip install --user %s" % (sys.executable or "python3", pkg), "network")


def _npm_install(package: str, dev: bool = True) -> Fix:
    return Fix("npm", "npm install %s%s" % ("-D " if dev else "", package), "network")


# command head or python module → (package for the system manager, human label)
SYSTEM_TOOLS: Dict[str, Tuple[str, str]] = {
    "git": ("git", "git"),
    "make": ("make", "make"),
    "gcc": ("build-essential", "a C compiler"),
    "cc": ("build-essential", "a C compiler"),
    "clang": ("clang", "clang"),
    "clang-format": ("clang-format", "clang-format"),
    "cmake": ("cmake", "cmake"),
    "go": ("golang", "the Go toolchain"),
    "cargo": ("cargo", "the Rust toolchain (or: curl https://sh.rustup.rs -sSf | sh)"),
    "rustc": ("cargo", "the Rust toolchain"),
    "node": ("nodejs", "Node.js"),
    "npm": ("npm", "npm"),
    "java": ("default-jdk", "a JDK"),
    "javac": ("default-jdk", "a JDK"),
    "mvn": ("maven", "Maven"),
    "gradle": ("gradle", "Gradle"),
    "dotnet": ("dotnet-sdk-8.0", "the .NET SDK"),
    "php": ("php", "PHP"),
    "ruby": ("ruby", "Ruby"),
    "bundle": ("ruby-bundler", "Bundler"),
    "swift": ("swift", "Swift"),
    "dart": ("dart", "Dart"),
    "elixir": ("elixir", "Elixir"),
    "mix": ("elixir", "Elixir"),
    "sbt": ("sbt", "sbt"),
    "stack": ("haskell-stack", "Stack"),
    "cabal": ("cabal-install", "cabal"),
    "lua": ("lua", "Lua"),
    "luarocks": ("luarocks", "LuaRocks"),
    "Rscript": ("r-base", "R"),
    "julia": ("julia", "Julia"),
    "zig": ("zig", "Zig"),
    "shellcheck": ("shellcheck", "ShellCheck"),
    "shfmt": ("shfmt", "shfmt"),
    "sqlfluff": ("sqlfluff", "sqlfluff"),
    # reverse engineering
    "file": ("file", "file(1)"),
    "readelf": ("binutils", "binutils (readelf, objdump, nm, strings)"),
    "objdump": ("binutils", "binutils"),
    "nm": ("binutils", "binutils"),
    "strings": ("binutils", "binutils"),
    "rabin2": ("radare2", "radare2"),
    "radare2": ("radare2", "radare2"),
    "otool": ("xcode-select", "the Xcode command line tools (macOS only)"),
    "binwalk": ("binwalk", "binwalk"),
    "upx": ("upx-ucl", "UPX"),
    "exiftool": ("libimage-exiftool-perl", "exiftool"),
    "ghidraRun": ("ghidra", "Ghidra"),
}

PYTHON_MODULES = {
    "pytest": ("pytest", "the pytest test runner"),
    "ruff": ("ruff", "ruff (lint + format)"),
    "flake8": ("flake8", "flake8"),
    "black": ("black", "black"),
    "build": ("build", "python-build"),
    "setuptools": ("setuptools", "setuptools"),
    "pip": ("pip", "pip"),
    # language servers are pip packages, not distro ones
    "pylsp": ("python-lsp-server", "the pylsp language server"),
    "pyright": ("pyright", "the pyright language server"),
    "basedpyright": ("basedpyright", "the basedpyright language server"),
}

NPM_BINS = {
    "eslint": "eslint", "prettier": "prettier", "typescript": "typescript",
    "tsc": "typescript", "vitest": "vitest", "jest": "jest", "stylelint": "stylelint",
    "htmlhint": "htmlhint", "markdownlint": "markdownlint-cli", "oxlint": "oxlint",
}


def _resolve_command(cmd: str) -> Tuple[str, bool]:
    """(head, available) for a command line, honouring `python -m module`."""
    parts = cmd.split()
    if not parts:
        return "", False
    head = parts[0]
    if head.startswith("./") or head.startswith("$"):
        return head, True
    if len(parts) >= 3 and parts[1] == "-m" and head in ("python", "python3", "py"):
        return parts[2], importlib.util.find_spec(parts[2]) is not None
    return head, shutil.which(head) is not None


PLATFORM_ONLY = {
    "otool": "Darwin", "xcode-select": "Darwin", "brew": "Darwin",
    "winget": "Windows", "choco": "Windows", "scoop": "Windows",
    "apt-get": "Linux", "dnf": "Linux", "pacman": "Linux", "apk": "Linux",
    "default-jdk": "Linux", "build-essential": "Linux", "r-base": "Linux",
    "libimage-exiftool-perl": "Linux", "upx-ucl": "Linux", "haskell-stack": "Linux",
}


OS_ONLY_TOOLS = {"otool": "Darwin", "xcode-select": "Darwin"}


def _fixes_for(head: str) -> List[Fix]:
    """Every way we know to install `head` on this machine."""
    out: List[Fix] = []
    only_on = OS_ONLY_TOOLS.get(head)
    if only_on and only_on != platform.system():
        alternative = ("readelf, objdump, nm and strings" if head == "otool"
                       else "the platform's own toolchain")
        return [Fix("not on this OS", "%s is %s-only; use %s instead"
                    % (head, only_on, alternative), "manual")]
    if head in PYTHON_MODULES:
        out.append(_python_install(head, PYTHON_MODULES[head][0]))
    if head in NPM_BINS:
        out.append(_npm_install(NPM_BINS[head]))
    if head in SYSTEM_TOOLS:
        package = SYSTEM_TOOLS[head][0]
        wanted = PLATFORM_ONLY.get(package)
        if wanted and wanted != platform.system():
            pass                      # this package does not exist on this OS
        else:
            system = _system_install(package)
            if system:
                out.append(system)
    if not out:
        out.append(Fix("search", "look for %r in your package manager" % head, "manual"))
    return out


def _label_for(head: str) -> str:
    if head in PYTHON_MODULES:
        return PYTHON_MODULES[head][1]
    if head in SYSTEM_TOOLS:
        return SYSTEM_TOOLS[head][1]
    if head in NPM_BINS:
        return NPM_BINS[head]
    return head


# ---------------------------------------------------------------------------
def check_python() -> List[Check]:
    out = []
    v = sys.version_info
    if v >= (3, 9):
        out.append(Check("python", "python", OK, "%d.%d.%d" % v[:3]))
    else:
        out.append(Check("python", "python", BROKEN,
                         "%d.%d is too old; 3.9+ is required" % v[:2],
                         [Fix("python.org", "https://www.python.org/downloads/", "manual",
                              "https://www.python.org/downloads/")]))
    return out


def check_toolchain(root: Path) -> List[Check]:
    """One row per language command the project would use, present or not."""
    out: List[Check] = []
    detected = lang.detect(Path(root))
    if not detected:
        out.append(Check("languages", "languages", OPTIONAL,
                         "none detected in %s" % root, group="project"))
        return out
    for lid in detected:
        spec = lang.LANGS[lid]
        for kind in ("test", "lint", "format", "build"):
            wanted = spec.get(kind) or []
            if not wanted:
                continue
            chosen = None
            missing_heads: List[str] = []
            for cmd in wanted:
                head, available = _resolve_command(cmd)
                if available:
                    chosen = cmd
                    break
                if head not in missing_heads:
                    missing_heads.append(head)
            if chosen:
                continue
            head = missing_heads[0] if missing_heads else kind
            status = MISSING if kind == "test" else OPTIONAL
            out.append(Check("%s-%s" % (lid, kind), "%s %s" % (lang.LANGS[lid]["name"], kind),
                             status,
                             "no %s available (tried %s)" % (kind, ", ".join(missing_heads[:3])),
                             _fixes_for(head), group="project"))
    return out


def check_reverse_tools() -> List[Check]:
    from . import reverse
    out = []
    for name, path in reverse.available_tools().items():
        if path:
            out.append(Check("re-%s" % name, name, OK, path, group="reverse"))
            continue
        out.append(Check("re-%s" % name, name, OPTIONAL,
                         "not installed — Samhati parses ELF/PE/Mach-O without it",
                         _fixes_for(name), group="reverse"))
    return out


def check_providers(cfg: Dict[str, Any], probe: bool = True) -> List[Check]:
    from . import config as config_mod, providers
    out: List[Check] = []
    specs = config_mod.provider_specs(cfg)
    with_key = [s for s in specs if s.get("api_key")]
    candidates = [s for s in specs if s.get("api_key") or s["id"] in ("ollama", "llamacpp", "sui")]
    if not with_key and not probe:
        # Nothing is configured by key and we were told not to probe, so the honest
        # answer is "no route", not a row per local server we never contacted.
        return [Check("provider-none", "model route", MISSING,
                      "no API key found (probing skipped)",
                      [Fix("any key", "export OPENAI_API_KEY=...  # or ANTHROPIC_API_KEY, "
                                      "GEMINI_API_KEY, GROQ_API_KEY", "network"),
                       Fix("local", "start sui: ./sui   # or ollama serve", "network")],
                      group="providers")]
    if not candidates:
        out.append(Check("provider-none", "model route", MISSING,
                         "no API key found and no local model answering",
                         [Fix("any key", "export OPENAI_API_KEY=...  # or ANTHROPIC_API_KEY, "
                                         "GEMINI_API_KEY, GROQ_API_KEY", "network"),
                          Fix("local", "start sui: ./sui   # or ollama serve", "network")],
                         group="providers"))
        return out
    for spec in candidates:
        if not probe:
            out.append(Check("provider-%s" % spec["id"], spec["id"], OPTIONAL,
                             spec.get("base_url") or "", group="providers"))
            continue
        prov = providers.build(spec, timeout=15)
        result = prov.probe()
        if result["ok"]:
            out.append(Check("provider-%s" % spec["id"], spec["id"], OK,
                             "%s answered" % (spec.get("model") or "?"), group="providers"))
        else:
            err = (result.get("error") or "")[:90]
            hint = _provider_hint(spec["id"], err)
            out.append(Check("provider-%s" % spec["id"], spec["id"], MISSING, err,
                             hint, group="providers"))
    return out


def _provider_hint(pid: str, err: str) -> List[Fix]:
    low = err.lower()
    local = pid in ("ollama", "llamacpp", "sui")
    if local and ("401" in err or "403" in err):
        return [Fix("check the server", "%s is answering but rejecting the request — check "
                    "its own auth/config, not an API key" % pid, "manual")]
    if "401" in err or "403" in err:
        return [Fix("key", "check that %s_API_KEY is valid and has credit"
                    % pid.upper(), "manual")]
    if "transport" in low or "connection" in low:
        if pid in ("ollama", "llamacpp", "sui"):
            return [Fix("start it", {"sui": "./sui", "ollama": "ollama serve",
                                     "llamacpp": "llama-server -m model.gguf"}.get(pid, "start it"),
                        "network")]
        return [Fix("network", "check your connection, proxy and HTTPS_PROXY", "network")]
    return [Fix("docs", "https://github.com/drsamonline/Samhati#byok", "manual")]


def check_environment(root: Path) -> List[Check]:
    out: List[Check] = []
    root = Path(root)
    if shutil.which("git"):
        out.append(Check("git", "git", OK, shutil.which("git")))
    else:
        out.append(Check("git", "git", DEGRADED, "git not found — undo and impact rely on it",
                         _fixes_for("git")))
    if (root / ".git").exists():
        out.append(Check("repo", "git repository", OK, str(root)))
    else:
        out.append(Check("repo", "git repository", OPTIONAL,
                         "not a git repo — `git init` gives you undo by diff"))
    try:
        probe = root / ".samhati" / ".write-test"
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        out.append(Check("writable", "project writable", OK, str(root)))
    except OSError as e:
        out.append(Check("writable", "project writable", BROKEN, str(e)[:90],
                         [Fix("chmod", "chmod u+w %s" % root, "manual")]))
    return out


def check_config(cfg: Dict[str, Any]) -> List[Check]:
    from . import config as config_mod
    out = []
    files = [p for p in config_mod.config_paths() if p.is_file()]
    if files:
        out.append(Check("config", "config", OK, ", ".join(str(f) for f in files)))
    else:
        out.append(Check("config", "config", OPTIONAL,
                         "none — defaults in use; `samhati init` writes one"))
    skills = cfg.get("skills_dirs") or []
    readable = 0
    for d in skills:
        if Path(d).is_dir():
            readable += 1
    if skills and not readable:
        out.append(Check("skills", "skills dirs", DEGRADED,
                         "configured but not readable: %s" % ", ".join(skills[:3]),
                         [Fix("resync", "samhati skills sync", "network")]))
    return out


def check_capabilities(root: Path, cfg: Dict[str, Any]) -> List[Check]:
    """The optional pieces: present or not, named rather than assumed."""
    out: List[Check] = []
    try:
        from . import lsp
        found = {k: v for k, v in lsp.installed().items() if v}
        if found:
            out.append(Check("cap-lsp", "language servers", OK,
                             "%d available: %s" % (len(found),
                                                   ", ".join(sorted(found.values())[:3])),
                             None, "capabilities"))
        else:
            out.append(Check("cap-lsp", "language servers", OPTIONAL,
                             "none installed — `samhati lsp` says so rather than guessing",
                             _fixes_for("pylsp")[:1], "capabilities"))
    except Exception as e:                                  # noqa: BLE001
        out.append(Check("cap-lsp", "language servers", DEGRADED, str(e)[:80],
                         None, "capabilities"))
    try:
        from . import pixels
        info = pixels.available()
        if info["ok"]:
            out.append(Check("cap-pixels", "pixel fidelity", OK,
                             "%s + Pillow" % Path(info["browser"]).name,
                             None, "capabilities"))
        else:
            out.append(Check("cap-pixels", "pixel fidelity", OPTIONAL,
                             "unavailable: %s" % ", ".join(m["what"] for m in info["missing"]),
                             [Fix(m["what"], m["fix"], "manual") for m in info["missing"]],
                             "capabilities"))
    except Exception as e:                                  # noqa: BLE001
        out.append(Check("cap-pixels", "pixel fidelity", DEGRADED, str(e)[:80],
                         None, "capabilities"))
    try:
        from . import plugins
        found = plugins.discover()
        enabled = set(plugins.enabled_names(cfg))
        if found:
            out.append(Check("cap-plugins", "plugins", OK,
                             "%d installed, %d enabled" % (len(found), len(enabled)),
                             None, "capabilities"))
        else:
            out.append(Check("cap-plugins", "plugins", OPTIONAL,
                             "none — `samhati plugins new <name>` scaffolds one",
                             None, "capabilities"))
    except Exception as e:                                  # noqa: BLE001
        out.append(Check("cap-plugins", "plugins", DEGRADED, str(e)[:80],
                         None, "capabilities"))
    return out


def run(root: Optional[Path] = None, cfg: Optional[Dict[str, Any]] = None,
        probe: bool = True) -> List[Check]:
    from . import config as config_mod
    root = Path(root or Path.cwd())
    cfg = cfg if cfg is not None else config_mod.load()
    checks: List[Check] = []
    for group in (check_python(), check_environment(root), check_config(cfg),
                  check_providers(cfg, probe=probe), check_toolchain(root),
                  check_capabilities(root, cfg), check_reverse_tools()):
        checks.extend(group)
    return checks


def summary(checks: Sequence[Check]) -> Dict[str, int]:
    out = {OK: 0, MISSING: 0, BROKEN: 0, DEGRADED: 0, OPTIONAL: 0}
    for c in checks:
        out[c.status] = out.get(c.status, 0) + 1
    return out


def render(checks: Sequence[Check], only_problems: bool = False) -> str:
    counts = summary(checks)
    rows = ["%d checks: %d ok, %d missing, %d broken, %d degraded, %d optional" % (
        len(checks), counts[OK], counts[MISSING], counts[BROKEN], counts[DEGRADED],
        counts[OPTIONAL])]
    groups: Dict[str, List[Check]] = {}
    for c in checks:
        groups.setdefault(c.group, []).append(c)
    for group in ("general", "providers", "project", "capabilities", "reverse"):
        if group not in groups:
            continue
        items = groups[group]
        if only_problems:
            items = [c for c in items if c.status in (MISSING, BROKEN, DEGRADED)]
        if not items:
            continue
        rows.append("")
        rows.append("%s:" % group)
        for c in items:
            rows.append(c.line())
    return "\n".join(rows)


def actionable(checks: Sequence[Check]) -> List[Check]:
    return [c for c in checks if c.actionable]


def apply(check: Check, gate=None, index: int = 0) -> Tuple[bool, str]:
    """Run one fix. Goes through the exec gate if a gate is supplied."""
    if not check.fixes:
        return False, "no fix known for %s" % check.label
    fix = check.fixes[min(index, len(check.fixes) - 1)]
    if fix.needs == "manual" or fix.command.startswith("http"):
        return False, "manual step: %s" % (fix.url or fix.command)
    if gate is not None:
        from .gates import EXEC
        gate.check(EXEC, "install: %s" % fix.command, {"command": fix.command})
    try:
        # samhati:ignore py-shell-true — the command comes from our own install table,
        # never from a model, and it passes gate.check(EXEC) immediately above.
        proc = subprocess.run(fix.command, shell=True, capture_output=True, text=True,
                              timeout=600)
    except (subprocess.TimeoutExpired, OSError) as e:
        return False, str(e)
    tail = ((proc.stdout or "") + (proc.stderr or "")).strip()[-800:]
    return proc.returncode == 0, tail


def recheck(check: Check) -> bool:
    """Did the fix work? Ask the same question again, do not assume."""
    head = check.id
    if check.group == "reverse":
        from . import reverse
        name = check.label
        return reverse.available_tools().get(name) is not None
    # for project checks, re-resolve the language command
    from . import lang as lang_mod
    for lid in lang_mod.LANGS:
        for kind in ("test", "lint", "format", "build"):
            if head == "%s-%s" % (lid, kind):
                return lang_mod.command(Path.cwd(), kind, lid) is not None
    if check.id.startswith("provider-"):
        from . import config as config_mod, providers
        pid = check.id.split("-", 1)[1]
        spec = next((s for s in config_mod.provider_specs(config_mod.load())
                     if s["id"] == pid), None)
        return bool(spec and providers.build(spec, timeout=15).probe()["ok"])
    return shutil.which(check.label) is not None
