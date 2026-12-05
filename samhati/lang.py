"""The language registry.

Most coding agents are one language deep and fake the rest. This is the table that
makes Samhati polyglot: for each language, where its project root is, how to test
it, how to lint it, how to format it, what a symbol looks like and what an import
looks like.

Everything is data. Adding a language is a dict entry, not a code path, and every
consumer — `verify`, `fix`, `audit`, `perf`, `impact`, the repo map — reads from
here rather than guessing.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence

# On Windows the interpreter is `python`, not `python3`, and `shutil.which("python3")`
# is None. The registry stores the POSIX spelling; this rewrites it per platform in one
# place instead of doubling every table entry.
_IS_WINDOWS = os.name == "nt"


def native(cmd: Optional[str]) -> Optional[str]:
    """Rewrite a command for this platform. Only the interpreter token changes."""
    if not cmd or not _IS_WINDOWS:
        return cmd
    parts = cmd.split()
    if parts and parts[0] in ("python3", "python"):
        parts[0] = sys.executable or "python"
        return " ".join(parts)
    return cmd

# Commands are tried in order; the first whose first token is on PATH wins.
LANGS: Dict[str, dict] = {
    "python": {
        "name": "Python", "ext": [".py", ".pyi"],
        "markers": ["pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "Pipfile", "tox.ini"],
        "test": ["python3 -m pytest -q", "python3 -m unittest discover -q -s tests",
                 "python3 -m unittest discover -q", "pytest -q"],
        "lint": ["python3 -m ruff check .", "ruff check .", "python3 -m flake8 .", "flake8 ."],
        "format": ["python3 -m ruff format .", "ruff format .", "python3 -m black .", "black ."],
        "build": ["python3 -m build --no-isolation"],
        "comment": "#",
        "symbols": [r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)", r"^\s*class\s+([A-Za-z_]\w*)"],
        "imports": [r"^\s*from\s+([\w.]+)\s+import", r"^\s*import\s+([\w.]+)"],
    },
    "javascript": {
        "name": "JavaScript", "ext": [".js", ".mjs", ".cjs", ".jsx"],
        "markers": ["package.json", "jsconfig.json"],
        "test": ["npm test --silent", "pnpm test", "yarn test"],
        "lint": ["npx --no-install eslint .", "npx --no-install oxlint ."],
        "format": ["npx --no-install prettier --write .", "npx --no-install biome format --write ."],
        "build": ["npm run build --silent"],
        "comment": "//",
        "symbols": [r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)",
                    r"^\s*class\s+([A-Za-z_$][\w$]*)",
                    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*="],
        "imports": [r"""from\s+['"]([^'"]+)['"]""", r"""require\(\s*['"]([^'"]+)['"]\s*\)"""],
    },
    "typescript": {
        "name": "TypeScript", "ext": [".ts", ".tsx", ".mts", ".cts"],
        "markers": ["tsconfig.json"],
        "test": ["npm test --silent", "npx --no-install vitest run", "npx --no-install jest --silent"],
        "lint": ["npx --no-install tsc --noEmit", "npx --no-install eslint ."],
        "format": ["npx --no-install prettier --write ."],
        "build": ["npm run build --silent", "npx --no-install tsc -b"],
        "comment": "//",
        "symbols": [r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)",
                    r"^\s*(?:export\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)",
                    r"^\s*(?:export\s+)?(?:interface|type|enum)\s+([A-Za-z_$][\w$]*)",
                    r"^\s*(?:export\s+)?(?:const|let)\s+([A-Za-z_$][\w$]*)\s*[:=]"],
        "imports": [r"""from\s+['"]([^'"]+)['"]""", r"""import\(\s*['"]([^'"]+)['"]\s*\)"""],
    },
    "rust": {
        "name": "Rust", "ext": [".rs"],
        "markers": ["Cargo.toml"],
        "test": ["cargo test --quiet"],
        "lint": ["cargo clippy --quiet -- -D warnings", "cargo check --quiet"],
        "format": ["cargo fmt"],
        "build": ["cargo build --quiet"],
        "comment": "//",
        "symbols": [r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)",
                    r"^\s*(?:pub\s+)?(?:struct|enum|trait|union)\s+([A-Za-z_]\w*)",
                    r"^\s*impl(?:<[^>]*>)?\s+([A-Za-z_]\w*)"],
        "imports": [r"^\s*use\s+([\w:]+)", r"^\s*mod\s+([A-Za-z_]\w*)"],
    },
    "go": {
        "name": "Go", "ext": [".go"],
        "markers": ["go.mod"],
        "test": ["go test ./..."],
        "lint": ["go vet ./..."],
        "format": ["gofmt -w ."],
        "build": ["go build ./..."],
        "comment": "//",
        "symbols": [r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)", r"^type\s+([A-Za-z_]\w*)"],
        "imports": [r'^\s*(?:[\w.]+\s+)?"([\w./\-]+)"'],
    },
    "java": {
        "name": "Java", "ext": [".java"],
        "markers": ["pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle"],
        "test": ["mvn -q -B test", "gradle test --quiet", "./gradlew test --quiet"],
        "lint": ["mvn -q -B -DskipTests compile", "gradle compileJava --quiet"],
        "format": ["mvn -q -B spotless:apply", "gradle spotlessApply --quiet"],
        "build": ["mvn -q -B -DskipTests package", "gradle build -x test --quiet"],
        "comment": "//",
        "symbols": [r"^\s*(?:public|private|protected)?\s*(?:static\s+)?(?:final\s+)?class\s+(\w+)",
                    r"^\s*(?:public|private|protected)\s+[\w<>\[\],\s]+\s+(\w+)\s*\("],
        "imports": [r"^\s*import\s+(?:static\s+)?([\w.]+)"],
    },
    "kotlin": {
        "name": "Kotlin", "ext": [".kt", ".kts"],
        "markers": ["build.gradle.kts"],
        "test": ["gradle test --quiet", "./gradlew test --quiet"],
        "lint": ["gradle compileKotlin --quiet"],
        "format": ["ktlint -F"],
        "build": ["gradle build -x test --quiet"],
        "comment": "//",
        "symbols": [r"^\s*(?:private\s+|internal\s+|public\s+)?(?:suspend\s+)?fun\s+(?:<[^>]*>\s*)?([A-Za-z_]\w*)",
                    r"^\s*(?:data\s+|sealed\s+|open\s+|abstract\s+)?class\s+([A-Za-z_]\w*)"],
        "imports": [r"^\s*import\s+([\w.]+)"],
    },
    "c": {
        "name": "C", "ext": [".c", ".h"],
        "markers": ["Makefile", "CMakeLists.txt", "meson.build", "configure.ac"],
        "test": ["make test", "ctest --output-on-failure"],
        "lint": ["make lint"],
        "format": ["clang-format -i $(git ls-files '*.c' '*.h')"],
        "build": ["make"],
        "comment": "//",
        "symbols": [r"^[A-Za-z_][\w\s\*]*\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*\{",
                    r"^\s*(?:typedef\s+)?(?:struct|enum|union)\s+(\w+)"],
        "imports": [r'^\s*#\s*include\s+[<"]([^>"]+)[>"]'],
    },
    "cpp": {
        "name": "C++", "ext": [".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx", ".ipp"],
        "markers": ["CMakeLists.txt", "meson.build"],
        "test": ["ctest --output-on-failure", "make test"],
        "lint": ["clang-tidy"],
        "format": ["clang-format -i $(git ls-files '*.cpp' '*.hpp')"],
        "build": ["cmake --build build"],
        "comment": "//",
        "symbols": [r"^\s*(?:[\w:]+::)?([A-Za-z_]\w*)\s*\([^;]*\)\s*(?:const\s*)?\{",
                    r"^\s*(?:class|struct|namespace)\s+(\w+)"],
        "imports": [r'^\s*#\s*include\s+[<"]([^>"]+)[>"]'],
    },
    "csharp": {
        "name": "C#", "ext": [".cs"],
        "markers": ["*.csproj", "*.sln"],
        "test": ["dotnet test --nologo -v q"],
        "lint": ["dotnet build --nologo -v q"],
        "format": ["dotnet format"],
        "build": ["dotnet build --nologo -v q"],
        "comment": "//",
        "symbols": [r"^\s*(?:public|internal|private|protected)?\s*(?:static\s+|sealed\s+|abstract\s+)?(?:class|record|struct|interface|enum)\s+(\w+)",
                    r"^\s*(?:public|private|protected|internal)\s+[\w<>\[\],\s]+\s+(\w+)\s*\("],
        "imports": [r"^\s*using\s+([\w.]+)\s*;"],
    },
    "ruby": {
        "name": "Ruby", "ext": [".rb", ".rake"],
        "markers": ["Gemfile", "*.gemspec", "Rakefile"],
        "test": ["bundle exec rspec", "bundle exec rake test", "ruby -Ilib -e 'Dir[\"test/**/*_test.rb\"].each{|f| require File.expand_path(f)}'"],
        "lint": ["bundle exec rubocop"],
        "format": ["bundle exec rubocop -a"],
        "build": [],
        "comment": "#",
        "symbols": [r"^\s*def\s+(?:self\.)?([A-Za-z_]\w*[?!=]?)", r"^\s*(?:class|module)\s+([A-Z]\w*)"],
        "imports": [r"""require(?:_relative)?\s+['"]([^'"]+)['"]"""],
    },
    "php": {
        "name": "PHP", "ext": [".php"],
        "markers": ["composer.json"],
        "test": ["vendor/bin/phpunit", "php artisan test"],
        "lint": ["php -l"],
        "format": ["vendor/bin/php-cs-fixer fix"],
        "build": [],
        "comment": "//",
        "symbols": [r"^\s*(?:public|private|protected|static|\s)*function\s+(\w+)", r"^\s*(?:class|interface|trait)\s+(\w+)"],
        "imports": [r"^\s*use\s+([\w\\]+)"],
    },
    "swift": {
        "name": "Swift", "ext": [".swift"],
        "markers": ["Package.swift", "*.xcodeproj"],
        "test": ["swift test"],
        "lint": ["swift build"],
        "format": ["swift-format format -i -r ."],
        "build": ["swift build"],
        "comment": "//",
        "symbols": [r"^\s*(?:public\s+|private\s+|internal\s+)?func\s+(\w+)",
                    r"^\s*(?:public\s+|final\s+)?(?:class|struct|enum|protocol|actor)\s+(\w+)"],
        "imports": [r"^\s*import\s+(\w+)"],
    },
    "dart": {
        "name": "Dart", "ext": [".dart"],
        "markers": ["pubspec.yaml"],
        "test": ["dart test", "flutter test"],
        "lint": ["dart analyze", "flutter analyze"],
        "format": ["dart format ."],
        "build": ["dart pub get"],
        "comment": "//",
        "symbols": [r"^\s*(?:[\w<>?]+\s+)+([A-Za-z_]\w*)\s*\(", r"^\s*(?:abstract\s+)?class\s+(\w+)"],
        "imports": [r"""import\s+['"]([^'"]+)['"]"""],
    },
    "elixir": {
        "name": "Elixir", "ext": [".ex", ".exs"],
        "markers": ["mix.exs"],
        "test": ["mix test"],
        "lint": ["mix compile --warnings-as-errors"],
        "format": ["mix format"],
        "build": ["mix compile"],
        "comment": "#",
        "symbols": [r"^\s*defp?\s+(\w+[?!]?)", r"^\s*defmodule\s+([\w.]+)"],
        "imports": [r"^\s*(?:import|alias|use|require)\s+([\w.]+)"],
    },
    "scala": {
        "name": "Scala", "ext": [".scala", ".sc"],
        "markers": ["build.sbt"],
        "test": ["sbt test"],
        "lint": ["sbt compile"],
        "format": ["sbt scalafmt"],
        "build": ["sbt compile"],
        "comment": "//",
        "symbols": [r"^\s*(?:private\s+|override\s+)?def\s+(\w+)", r"^\s*(?:case\s+)?(?:class|object|trait)\s+(\w+)"],
        "imports": [r"^\s*import\s+([\w.{}_, ]+)"],
    },
    "haskell": {
        "name": "Haskell", "ext": [".hs", ".lhs"],
        "markers": ["*.cabal", "stack.yaml", "cabal.project"],
        "test": ["stack test", "cabal test"],
        "lint": ["stack build", "cabal build"],
        "format": ["ormolu --mode inplace $(git ls-files '*.hs')"],
        "build": ["stack build", "cabal build"],
        "comment": "--",
        "symbols": [r"^([a-z_][\w']*)\s*::", r"^(?:data|newtype|type|class)\s+([A-Z]\w*)"],
        "imports": [r"^\s*import\s+(?:qualified\s+)?([\w.]+)"],
    },
    "lua": {
        "name": "Lua", "ext": [".lua"],
        "markers": ["*.rockspec"],
        "test": ["busted", "luarocks test"],
        "lint": ["luacheck ."],
        "format": ["stylua ."],
        "build": [],
        "comment": "--",
        "symbols": [r"^\s*(?:local\s+)?function\s+([\w.:]+)"],
        "imports": [r"""require\(?['"]([^'"]+)['"]"""],
    },
    "r": {
        "name": "R", "ext": [".R", ".r"],
        "markers": ["DESCRIPTION", "*.Rproj"],
        "test": ["Rscript -e 'testthat::test_dir(\"tests/testthat\")'"],
        "lint": ["Rscript -e 'lintr::lint_dir(\"R\")'"],
        "format": ["Rscript -e 'styler::style_dir(\".\")'"],
        "build": ["R CMD build ."],
        "comment": "#",
        "symbols": [r"^\s*([\w.]+)\s*<-\s*function"],
        "imports": [r"^\s*library\(([\w.]+)\)", r"^\s*require\(([\w.]+)\)"],
    },
    "julia": {
        "name": "Julia", "ext": [".jl"],
        "markers": ["Project.toml"],
        "test": ["julia --project -e 'using Pkg; Pkg.test()'"],
        "lint": ["julia --project -e 'using JET'"],
        "format": [],
        "build": [],
        "comment": "#",
        "symbols": [r"^\s*function\s+([\w.!]+)", r"^\s*(?:struct|mutable struct|abstract type|module)\s+(\w+)"],
        "imports": [r"^\s*(?:using|import)\s+([\w.]+)"],
    },
    "zig": {
        "name": "Zig", "ext": [".zig"],
        "markers": ["build.zig"],
        "test": ["zig build test"],
        "lint": ["zig build"],
        "format": ["zig fmt ."],
        "build": ["zig build"],
        "comment": "//",
        "symbols": [r"^\s*(?:pub\s+)?fn\s+(\w+)", r"^\s*(?:pub\s+)?const\s+(\w+)\s*=\s*(?:struct|enum|union)"],
        "imports": [r"""@import\(\s*"([^"]+)"\s*\)"""],
    },
    "shell": {
        "name": "Shell", "ext": [".sh", ".bash", ".zsh"],
        "markers": ["*.sh"],
        "test": ["bats test/"],
        "lint": ["shellcheck $(git ls-files '*.sh')"],
        "format": ["shfmt -w ."],
        "build": [],
        "comment": "#",
        "symbols": [r"^\s*(?:function\s+)?([A-Za-z_]\w*)\s*\(\)\s*\{"],
        "imports": [r"^\s*(?:source|\.)\s+([^\s;]+)"],
    },
    "sql": {
        "name": "SQL", "ext": [".sql"],
        "markers": ["*.sql"],
        "test": [], "lint": ["sqlfluff lint ."], "format": ["sqlfluff fix ."], "build": [],
        "comment": "--",
        "symbols": [r"(?i)^\s*create\s+(?:or\s+replace\s+)?(?:table|view|function|procedure)\s+([\w.]+)"],
        "imports": [],
    },
    "html": {
        "name": "HTML", "ext": [".html", ".htm"],
        "markers": ["*.html"], "test": [], "lint": ["npx --no-install htmlhint **/*.html"],
        "format": ["npx --no-install prettier --write **/*.html"], "build": [],
        "comment": "<!--",
        "symbols": [r"<(?!(?:br|hr|img|input|meta|link)\b)([a-zA-Z][\w-]*)[^>]*id="],
        "imports": [r"""<script[^>]+src=["']([^"']+)["']"""],
    },
    "css": {
        "name": "CSS", "ext": [".css", ".scss", ".sass", ".less"],
        "markers": ["*.css"], "test": [], "lint": ["npx --no-install stylelint **/*.css"],
        "format": ["npx --no-install prettier --write **/*.css"], "build": [],
        "comment": "/*",
        "symbols": [r"^\s*\.([\w-]+)\s*\{"],
        "imports": [r"""@import\s+['"]([^'"]+)['"]"""],
    },
    "markdown": {
        "name": "Markdown", "ext": [".md", ".mdx"],
        "markers": ["*.md"], "test": [], "lint": ["npx --no-install markdownlint ."],
        "format": ["npx --no-install prettier --write **/*.md"], "build": [],
        "comment": "<!--",
        "symbols": [r"^(#{1,6})\s+(.+)$"],
        "imports": [r"\]\(([^)]+)\)"],
    },
}

EXT_TO_LANG = {}
for _lid, _spec in LANGS.items():
    for _e in _spec["ext"]:
        EXT_TO_LANG.setdefault(_e.lower(), _lid)


#: A language that is a superset of another shares its rules. TypeScript is JavaScript with
#: types, and `strcpy` in C++ is the same call it is in C — so a rule written for the base
#: language applies to the extension. Without this, every JavaScript rule silently skipped
#: every `.ts` file, which was true of 8 repositories in one estate.
LANG_FAMILY = {
    "typescript": ("javascript",),
    "cpp": ("c",),
    "tsx": ("typescript", "javascript"),
}


def family(lang_id: str) -> set:
    """The languages whose rules apply to this one, including itself."""
    out = {lang_id}
    for parent in LANG_FAMILY.get(lang_id, ()):
        out |= family(parent)
    return out


def lang_of(path) -> Optional[str]:
    return EXT_TO_LANG.get(Path(str(path)).suffix.lower())


def has_marker(root: Path, lang: str) -> bool:
    for marker in LANGS[lang]["markers"]:
        if "*" in marker:
            if list(Path(root).glob(marker))[:1]:
                return True
        elif (Path(root) / marker).is_file():
            return True
    return False


def detect(root: Path, max_files: int = 4000) -> List[str]:
    """Languages present in this project, most evidenced first."""
    root = Path(root)
    scores: Dict[str, int] = {}
    for lang in LANGS:
        if has_marker(root, lang):
            scores[lang] = scores.get(lang, 0) + 50
    skip = {".git", "node_modules", "__pycache__", "dist", "build", "target", ".venv", "vendor", "Pods"}
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip and not d.startswith(".")]
        for name in filenames:
            lang = lang_of(name)
            if lang:
                scores[lang] = scores.get(lang, 0) + 1
            seen += 1
            if seen > max_files:
                break
        if seen > max_files:
            break
    return [k for k, _ in sorted(scores.items(), key=lambda kv: -kv[1]) if scores[k]]


def primary(root: Path) -> Optional[str]:
    found = detect(root)
    return found[0] if found else None


def _available(cmd: str) -> bool:
    parts = cmd.split()
    head = parts[0]
    if head.startswith("./") or head.startswith("$"):
        return True
    if shutil.which(head) is None:
        return False
    # `python3 -m pytest` passes the which() test even when pytest is not installed,
    # which turns a missing tool into a fake test failure. Check the module instead.
    if len(parts) >= 3 and parts[1] == "-m" and head in ("python", "python3", "py"):
        import importlib.util
        try:
            return importlib.util.find_spec(parts[2]) is not None
        except (ImportError, ValueError):
            return False
    if _IS_WINDOWS and head == "python3":
        return shutil.which("python") is not None or bool(sys.executable)
    return True


def first_available(commands: Sequence[str]) -> Optional[str]:
    for cmd in commands or ():
        if _available(cmd):
            return native(cmd)
    return None


def command(root: Path, kind: str, lang: Optional[str] = None) -> Optional[str]:
    """The command to run for `kind` (test/lint/format/build) in this project."""
    root = Path(root)
    langs = [lang] if lang else detect(root)
    for lid in langs:
        if lid not in LANGS:
            continue
        cmd = first_available(LANGS[lid].get(kind) or ())
        if cmd:
            return cmd
    return None


def all_commands(root: Path, kind: str) -> List[dict]:
    """Every `kind` command for every language present, for a polyglot repo."""
    out = []
    for lid in detect(root):
        cmd = first_available(LANGS[lid].get(kind) or ())
        if cmd:
            out.append({"lang": lid, "command": cmd})
    return out


def coverage() -> Dict[str, List[str]]:
    """Which languages are detected, and which of those have rules.

    The README claims a number. This is where that number comes from, so the claim can be
    checked instead of remembered.
    """
    from . import audit, perf
    detected = sorted({v for v in EXT_TO_LANG.values()})
    own: set = set()
    for row in audit.RULES:
        if row[2] not in ("*", None):
            own.add(row[2])
    for table in (perf.LINE_RULES, perf.LOOP_RULES):
        for row in table:
            if row[2] not in ("*", None):
                own.add(row[2])
    scanned = sorted(l for l in detected if own & family(l))
    return {"detected": detected, "with_rules": scanned,
            "detected_only": [l for l in detected if l not in scanned]}


def describe(lang: str) -> str:
    spec = LANGS.get(lang)
    if not spec:
        return lang
    return "%s (%s)" % (spec["name"], ", ".join(spec["ext"]))
