"""Security, deterministically.

Every coding agent will happily write `shell=True`, `eval()`, `innerHTML =` and a
committed `.env`, then review its own work and call it clean. This module is the
part that does not trust the author — including when the author is the model.

Rules are data: id, severity, languages, a regex, what it means, and how to fix it.
No model, no network, no false confidence — every finding quotes the line it came
from so you can judge it yourself.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from .paths import rel as rel_posix
from typing import Dict, Iterable, List, Optional, Sequence

HIGH, MEDIUM, LOW = "high", "medium", "low"
RANK = {LOW: 1, MEDIUM: 2, HIGH: 3}

# name, severity, languages ("*" = all), regex, message, fix
RULES = [
    # -- secrets ---------------------------------------------------------
    ("secret-aws-key", HIGH, "*", re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
     "AWS access key id in source", "Move it to an environment variable and rotate the key."),
    ("secret-private-key", HIGH, "*",
     re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"),
     "Private key committed to the repository", "Remove it, rotate the key, and add the path to .gitignore."),
    ("secret-github-token", HIGH, "*", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
     "GitHub token in source", "Revoke it and load it from the environment."),
    ("secret-openai-key", HIGH, "*", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_\-]{20,}\b"),
     "Provider API key in source", "Revoke it and load it from the environment."),
    ("secret-slack-token", HIGH, "*", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"),
     "Slack token in source", "Revoke it and load it from the environment."),
    ("secret-jwt", MEDIUM, "*", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b"),
     "A JWT is embedded in the source", "Tokens belong in a header at runtime, not in a file."),
    ("secret-assignment", HIGH, "*",
     re.compile(r"""(?i)\b(?:api[_-]?key|apikey|secret|passwd|password|access[_-]?token|auth[_-]?token|private[_-]?key)\b\s*[:=]\s*['"]([^'"]{12,})['"]"""),
     "A credential looks hard-coded", "Read it from the environment; never commit it."),

    # -- code execution --------------------------------------------------
    # A definition is not a call: `def eval(self, node)` is a method name, and a scanner
    # that reports its own vocabulary teaches people to ignore it.
    ("py-eval", HIGH, "python", re.compile(r"(?<![\w.])(?<!def )eval\s*\("),
     "eval() executes arbitrary code", "Use ast.literal_eval for data, or an explicit parser."),
    ("py-exec", HIGH, "python", re.compile(r"(?<![\w.])(?<!def )exec\s*\("),
     "exec() executes arbitrary code", "Remove it, or isolate it behind an explicit allowlist."),
    ("py-pickle", HIGH, "python", re.compile(r"\b(?:pickle|cPickle|dill|marshal)\.loads?\s*\("),
     "Unpickling untrusted data is remote code execution",
     "Use json, or a signature-verified payload."),
    ("py-yaml-load", HIGH, "python", re.compile(r"\byaml\.load\s*\((?![^)]*SafeLoader)(?![^)]*safe_load)"),
     "yaml.load without a safe loader can construct arbitrary objects",
     "Use yaml.safe_load()."),
    ("py-shell-true", HIGH, "python", re.compile(r"subprocess\.[A-Za-z_]+\([^)]*shell\s*=\s*True"),
     "shell=True with interpolated input is command injection",
     "Pass a list of arguments and keep shell=False."),
    ("py-os-system", HIGH, "python", re.compile(r"\bos\.(?:system|popen)\s*\("),
     "os.system runs through a shell", "Use subprocess.run([...]) with a list."),
    # MD5 as a file fingerprint is fine and standard (md5sum). It is broken *for
    # credentials*, so the rule only fires where the line is about one.
    ("py-weak-hash", MEDIUM, "python",
     re.compile(r"(?i)(?:passw|secret|token|auth|sign|hmac|salt).*hashlib\.(?:md5|sha1)\s*\("
                r"|hashlib\.(?:md5|sha1)\s*\([^)]*(?:passw|secret|token)"),
     "MD5/SHA-1 are broken for security use", "Use sha256 or a password KDF (scrypt, argon2)."),
    ("py-tls-verify-off", HIGH, "python",
     re.compile(r"(?:requests|httpx|urllib|Session|session|client|Client)[^\n]*verify\s*=\s*False"),
     "TLS verification disabled on an HTTP client",
     "Remove verify=False; fix the certificate instead."),
    ("py-random-token", MEDIUM, "python",
     re.compile(r"\brandom\.(?:random|randint|choice|choices|sample)\s*\((?=[^\n]*(?:token|secret|password|otp|nonce))"),
     "random is not cryptographically secure", "Use secrets.token_urlsafe()."),

    ("js-eval", HIGH, "javascript", re.compile(r"(?<![\w.$])eval\s*\("),
     "eval() executes arbitrary code", "Parse the data instead of evaluating it."),
    ("js-new-function", HIGH, "javascript", re.compile(r"new\s+Function\s*\("),
     "new Function is eval by another name", "Remove it."),
    # The literal check is in code, not in a lookahead: `\s*` backtracks and lets the
    # guard pass, so `innerHTML = ''` was reported as XSS.
    ("js-innerhtml", HIGH, "javascript", re.compile(r"\.innerHTML\s*=\s*\S"),
     "innerHTML with a variable is XSS", "Use textContent, or sanitise with DOMPurify."),
    ("js-dangerously-set", HIGH, "javascript", re.compile(r"dangerouslySetInnerHTML"),
     "React raw HTML injection", "Sanitise the HTML before it reaches the component."),
    ("js-child-process", HIGH, "javascript", re.compile(r"child_process['\"]?\s*\)?\.?(?:exec|execSync)\s*\("),
     "exec() with interpolated input is command injection",
     "Use execFile/spawn with an argument array."),
    ("js-document-write", MEDIUM, "javascript", re.compile(r"document\.write\s*\("),
     "document.write can inject markup", "Build DOM nodes instead."),
    ("js-prototype-pollution", MEDIUM, "javascript", re.compile(r"\b(?:Object\.assign|\.\.\.)\s*\(?\s*(?:req\.body|params|userInput)"),
     "Merging user input into an object allows prototype pollution",
     "Whitelist the keys you accept."),

    ("go-tls-insecure", HIGH, "go", re.compile(r"InsecureSkipVerify\s*:\s*true"),
     "TLS verification disabled", "Remove it; fix the certificate chain."),
    ("rust-unsafe", MEDIUM, "rust", re.compile(r"\bunsafe\s*\{"),
     "unsafe block — memory safety is now your responsibility",
     "Justify it in a comment and keep it as small as possible."),
    ("java-runtime-exec", HIGH, "java", re.compile(r"Runtime\.getRuntime\(\)\.exec\s*\("),
     "Runtime.exec with interpolated input is command injection",
     "Use ProcessBuilder with an argument list."),
    ("java-deserialisation", HIGH, "java", re.compile(r"new\s+ObjectInputStream\s*\("),
     "Java deserialisation of untrusted bytes is RCE",
     "Use a whitelisting ObjectInputFilter, or JSON."),
    ("php-code-exec", HIGH, "php", re.compile(r"\b(?:eval|system|shell_exec|passthru|popen)\s*\("),
     "Shell or code execution in PHP", "Avoid it; if unavoidable, escapeshellarg every part."),
    ("rb-eval", HIGH, "ruby", re.compile(r"(?<![\w.])(?<!def )eval\s*\("),
     "eval executes arbitrary code", "Use a parser."),
    ("c-unsafe-string", HIGH, "c", re.compile(r"\b(?:strcpy|strcat|sprintf|gets|scanf)\s*\("),
     "Unbounded string copy — buffer overflow", "Use strlcpy/strlcat/snprintf and check lengths."),

    # -- injection -------------------------------------------------------
    ("sql-concat", HIGH, "*",
     re.compile(r"""(?i)(?:SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM)[^;"'\n]{0,120}['"]\s*\+\s*[A-Za-z_$]"""),
     "SQL built by string concatenation", "Use a parameterised query."),
    # The keyword alone is not SQL: `f"updated demo/index.html"` is a print statement.
    # It must be SQL syntax with an interpolation in it.
    ("sql-fstring", HIGH, "python",
     re.compile(r"""(?i)f['"][^'"]*(?:SELECT\s[^'"]*\bFROM\b|INSERT\s+INTO\b|"""
                r"""UPDATE\s+\w+\s+SET\b|DELETE\s+FROM\b)[^'"]*\{"""),
     "SQL built with an f-string", "Use a parameterised query; placeholders only."),
    ("sql-template-literal", HIGH, "javascript",
     # the keyword alone is not SQL: "Deleted session" is a message, not a statement
     re.compile(r"""(?i)`[^`]*(?:SELECT\s[^`]*\bFROM\b|INSERT\s+INTO\b|"""
                r"""UPDATE\s+\w+\s+SET\b|DELETE\s+FROM\b)[^`]*\$\{"""),
     "SQL built with a template literal", "Use a parameterised query."),

    # -- configuration ---------------------------------------------------
    ("debug-on", MEDIUM, "*", re.compile(r"(?i)\b(?:debug|DEBUG)\s*[:=]\s*True\b|app\.run\([^)]*debug\s*=\s*True"),
     "Debug mode enabled in code", "Read it from the environment and default to off."),
    ("chmod-777", HIGH, "*", re.compile(r"chmod\s+(?:-R\s+)?0?777\b"),
     "World-writable permissions", "Use 750 or 640 and set the owner explicitly."),
    ("unpinned-dependency", LOW, "*", re.compile(r"^(?!\s*#)\s*[A-Za-z0-9_.\-]+\s*(?:$|[><]=?|~=|\^)"),
     "Dependency is not pinned to an exact version", "Pin it, or commit a lockfile."),
    # ---- shell -------------------------------------------------------------
    # A shell script is the most common place to find a command built out of a variable.
    ("sh-curl-pipe-sh", HIGH, "shell",
     re.compile(r"\b(?:curl|wget)\b[^|\n]*\|\s*(?:sudo\s+)?(?:ba)?sh\b"),
     "Downloading a script and running it is remote code execution by design",
     "Download, read it, then run it — or pin a checksum."),
    ("sh-eval", HIGH, "shell", re.compile(r"^\s*eval\s"),
     "eval re-parses its argument, so a variable becomes code",
     "Use an array and \"$@\", or a case statement."),
    ("sh-unquoted-rm", MEDIUM, "shell",
     re.compile(r"\brm\s+(?:-[a-zA-Z]+\s+)*\$[A-Za-z_][A-Za-z0-9_]*(?=[/\s;&|]|$)"),
     "rm with an unquoted variable: an empty value deletes from the root",
     'Quote it: rm -rf -- "${DIR:?}/x"'),

    # ---- C# ----------------------------------------------------------------
    ("cs-binary-formatter", HIGH, "csharp", re.compile(r"\bBinaryFormatter\b"),
     "BinaryFormatter deserialises arbitrary types — remote code execution",
     "Use System.Text.Json or a schema-bound serialiser."),
    ("cs-sql-concat", HIGH, "csharp",
     re.compile(r"""(?i)"(?:SELECT\s[^"]*\bFROM\b|INSERT\s+INTO\b|UPDATE\s+\w+\s+SET\b|DELETE\s+FROM\b)[^"]*"\s*\+"""),
     "SQL built by concatenation", "Use SqlParameter or an ORM with parameters."),
    ("cs-process-start", HIGH, "csharp",
     re.compile(r"Process\.Start\s*\(\s*\$\""),
     "Process.Start with an interpolated command is command injection",
     "Pass the program and its arguments separately, and never a shell string."),
    ("cs-weak-hash", MEDIUM, "csharp", re.compile(r"\b(?:MD5|SHA1)\.Create\s*\("),
     "MD5/SHA-1 are broken for security use", "Use SHA256.Create() or Argon2."),

    # ---- Kotlin ------------------------------------------------------------
    ("kt-webview-js", HIGH, "kotlin", re.compile(r"javaScriptEnabled\s*=\s*true"),
     "A WebView with JavaScript on and no bridge check can run injected script",
     "Enable it only for your own content, and validate every addJavascriptInterface."),
    ("kt-sql-raw", HIGH, "kotlin",
     re.compile(r"rawQuery\s*\(\s*\$?\"[^\"]*\$\{"),
     "rawQuery with an interpolated value is SQL injection",
     "Use selectionArgs, or Room with parameters."),
    ("kt-ecb", MEDIUM, "kotlin", re.compile(r"""Cipher\.getInstance\s*\(\s*"AES/ECB"""),
     "ECB mode leaks plaintext structure", "Use AES/GCM/NoPadding."),

    # ---- Dart / Flutter ----------------------------------------------------
    ("dart-http-cleartext", MEDIUM, "dart", re.compile(r"""['"]http://(?!localhost|127\.0\.0\.1)"""),
     "Plain HTTP sends the request and its answer in the clear", "Use https://."),
    ("dart-bad-certificate", HIGH, "dart", re.compile(r"badCertificateCallback"),
     "Accepting any certificate disables TLS verification",
     "Pin the certificate, or remove the callback."),
    ("dart-webview-js", MEDIUM, "dart", re.compile(r"JavaScriptMode\.unrestricted"),
     "A Flutter WebView with unrestricted JavaScript", "Restrict it to your own origins."),

    # ---- Lua ---------------------------------------------------------------
    # `loadstring(s)` is the hazard; concatenation into it is the usual source of `s`
    ("lua-loadstring", HIGH, "lua",
     re.compile(r"\bloadstring\s*\(|\bload\s*\([^)]*(?:\.\.|\$\{)"),
     "Compiling a string as code is code injection",
     "Parse the data instead of executing it."),
    ("lua-os-execute", HIGH, "lua", re.compile(r"\bos\.execute\s*\(\s*[^)]*\.\."),
     "os.execute with a concatenated command is command injection",
     "Pass a fixed command and arguments, and validate them."),

    # ---- Swift -------------------------------------------------------------
    ("swift-webview-js", MEDIUM, "swift", re.compile(r"javaScriptEnabled\s*=\s*true"),
     "A WKWebView with JavaScript enabled", "Load only your own origins."),
    ("swift-try-force", LOW, "swift", re.compile(r"\btry!\s"),
     "try! crashes the process on any error", "Use try? with a fallback, or propagate."),

    # ---- Elixir ------------------------------------------------------------
    ("ex-string-to-atom", MEDIUM, "elixir", re.compile(r"String\.to_atom\s*\("),
     "Converting user input to an atom exhausts the atom table — a DoS",
     "Use String.to_existing_atom/1, or keep it a string."),
    ("ex-code-eval", HIGH, "elixir", re.compile(r"Code\.eval_(?:string|quoted)\s*\("),
     "Evaluating a string as Elixir is code injection", "Pattern-match on known shapes."),

    # ---- Scala -------------------------------------------------------------
    ("scala-sql-interp", HIGH, "scala",
     # `s"…$id…"` builds the statement with the value in it; `sql"…"` (doobie) binds it
     re.compile(r"""(?i)(?<!sql)"(?:SELECT\s[^"]*\bFROM\b|"""
                r"""UPDATE\s+\w+\s+SET\b)[^"]*\$"""),
     "SQL built by interpolation", "Use a parameterised query (Anorm, Slick, Doobie)."),

    # ---- Julia -------------------------------------------------------------
    ("jl-eval", HIGH, "julia", re.compile(r"\b(?:eval|include_string)\s*\(\s*[^)]*\$"),
     "Evaluating interpolated text is code injection", "Parse the value, do not execute it."),

    # ---- R -----------------------------------------------------------------
    ("r-eval-parse", HIGH, "r", re.compile(r"\beval\s*\(\s*parse\s*\("),
     "eval(parse()) turns text into code", "Use a function, or match on known input."),

    # ---- Haskell -----------------------------------------------------------
    ("hs-unsafe-perform", MEDIUM, "haskell", re.compile(r"\bunsafePerformIO\b"),
     "unsafePerformIO breaks the guarantee the type system gives you",
     "Thread the effect through IO, or use an IORef."),

    # ---- HTML --------------------------------------------------------------
    ("html-javascript-href", MEDIUM, "html",
     re.compile(r"""(?i)href\s*=\s*["']?\s*javascript:"""),
     "A javascript: URL is an XSS vector", "Use a button with an event listener."),
    ("html-blank-noopener", LOW, "html",
     re.compile(r"""(?i)target\s*=\s*["']_blank["'](?![^>]*rel\s*=\s*["'][^"']*noopener)"""),
     "target=_blank without rel=noopener lets the new page reach window.opener",
     'Add rel="noopener noreferrer".'),

    # ---- Zig ---------------------------------------------------------------
    ("zig-undefined", LOW, "zig", re.compile(r"=\s*undefined\b"),
     "A value initialised to undefined is a trap waiting for a read",
     "Initialise it, or make the type optional."),
]

SKIP_DIRS = {".git", "node_modules", "__pycache__", "dist", "build", "target", ".venv",
             "venv", "vendor", "Pods", ".next", "coverage", ".mypy_cache"}

# Rules that must see raw text. A secret lives *inside* a string literal, and SQL is
# built out of one, so blanking literals before matching would hide both. Every other
# rule inspects code with literals blanked — which is why this scanner does not report
# its own rule table, or a docstring that mentions eval().
RAW_RULES = {
    "secret-aws-key", "secret-private-key", "secret-github-token", "secret-openai-key",
    "secret-slack-token", "secret-jwt", "secret-assignment",
    "sql-concat", "sql-fstring", "sql-template-literal",
    "unpinned-dependency",
    "cs-sql-concat", "scala-sql-interp", "kt-sql-raw", "kt-ecb",
    "dart-http-cleartext", "jl-eval", "kt-ecb",
    "html-javascript-href", "html-blank-noopener",
}

IGNORE = re.compile(r"samhati:\s*ignore(?:\s+([\w\-, ]+))?")


COMMENT_MARKERS = {
    "python": ("#",), "shell": ("#",), "ruby": ("#",), "r": ("#",), "julia": ("#",),
    "elixir": ("#",), "perl": ("#",), "yaml": ("#",), "toml": ("#",),
    "c": ("//",), "cpp": ("//",), "csharp": ("//",), "java": ("//",), "go": ("//",),
    "rust": ("//",), "swift": ("//",), "kotlin": ("//",), "dart": ("//",),
    "scala": ("//",), "zig": ("//",), "php": ("//", "#"),
    "javascript": ("//",), "typescript": ("//",),
    "lua": ("--",), "haskell": ("--",), "sql": ("--",),
    "html": (), "css": (), "markdown": (),
}


def blank_strings(text: str, lang_id: str) -> str:
    """Replace the *contents* of string literals with spaces, keeping offsets intact.

    Uses tokenize for Python (exact) and a quote-aware scanner elsewhere (good enough
    for the C-family, JS, Go, Rust, Java). Newlines are preserved so line numbers and
    column offsets stay correct.
    """
    if lang_id == "python":
        try:
            import io
            import tokenize
            out = []
            last = 0
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type in (tokenize.STRING, tokenize.COMMENT):
                    start = sum(len(l) + 1 for l in text.splitlines()[:tok.start[0] - 1]) + tok.start[1]
                    end = start + len(tok.string)
                    out.append(text[last:start])
                    out.append("".join(ch if ch in "\n\r" else " " for ch in tok.string))
                    last = end
            out.append(text[last:])
            return "".join(out)
        except (tokenize.TokenError, IndentationError, SyntaxError):
            pass
    # What starts a comment is a property of the language, not of the C family. Treating
    # `//` as a comment everywhere blanked every URL in every shell script, so a
    # `curl … | sh` rule could never fire.
    comments = COMMENT_MARKERS.get(lang_id, ("#",))
    # generic: blank single/double/backtick literals, respecting backslash escapes
    chars = list(text)
    i, n = 0, len(chars)
    while i < n:
        ch = chars[i]
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < n and chars[i] != quote:
                if chars[i] == "\\" and i + 1 < n:
                    if chars[i + 1] not in "\n":
                        chars[i] = " "
                    i += 1
                    if i < n and chars[i] not in "\n":
                        chars[i] = " "
                elif chars[i] not in "\n":
                    chars[i] = " "
                i += 1
            i += 1
            continue
        if ch == "#" and "#" in comments:
            while i < n and chars[i] != "\n":
                chars[i] = " "
                i += 1
            continue
        if ch == "/" and i + 1 < n and chars[i + 1] == "/" and "//" in comments:
            while i < n and chars[i] != "\n":
                chars[i] = " "
                i += 1
            continue
        i += 1
    return "".join(chars)
SECRET_FILES = re.compile(r"(?:^|/)(?:\.env(?:\..+)?|id_rsa|id_ed25519|.*\.pem|.*\.p12|.*\.pfx|.*\.keystore)$")
PLACEHOLDER = re.compile(r"(?i)^(?:x{3,}|changeme|placeholder|example|your[_-]|dummy|test|fake|<.*>|\$\{|\.\.\.)")


class Finding:
    __slots__ = ("rule", "severity", "file", "line", "message", "fix", "evidence")

    def __init__(self, rule: str, severity: str, file: str, line: int,
                 message: str, fix: str, evidence: str = ""):
        self.rule = rule
        self.severity = severity
        self.file = file
        self.line = line
        self.message = message
        self.fix = fix
        self.evidence = evidence

    def as_dict(self) -> dict:
        return {"rule": self.rule, "severity": self.severity, "file": self.file,
                "line": self.line, "message": self.message, "fix": self.fix,
                "evidence": self.evidence}

    def one_line(self) -> str:
        return "%s:%d  [%s] %s\n    %s" % (self.file or "?", self.line,
                                           self.severity.upper(), self.message, self.evidence.strip()[:160])


def entropy(value: str) -> float:
    if not value:
        return 0.0
    counts: Dict[str, int] = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    total = len(value)
    return -sum((c / total) * math.log2(c / total) for c in counts.values())


#: A bundler's output: `WebGLRenderer-Bizrl4Y9.js`, `index-a1b2c3d4.css`. The hash is the
#: tell, and nobody can act on a finding inside a file they did not write.
BUNDLE = re.compile(r"-[A-Za-z0-9_-]{8,}\.(?:m?js|cjs|css)$")


def _files(root: Path, limit: int = 4000) -> Iterable[Path]:
    from . import context
    for path in context.walk(Path(root), limit=limit):
        if BUNDLE.search(path.name):
            continue
        yield path


def _mask(line: str) -> str:
    """Never echo a secret back at the user in full."""
    def repl(m):
        v = m.group(0)
        return v[:4] + "…" + v[-2:] if len(v) > 10 else "…"
    return re.sub(r"[A-Za-z0-9_\-]{16,}", repl, line)


def scan(root: Optional[Path] = None, langs: Optional[Sequence[str]] = None,
         min_severity: str = LOW, limit: int = 500) -> List[Finding]:
    from . import lang as lang_mod
    root = Path(root or Path.cwd())
    if langs is None:
        langs = lang_mod.detect(root)
    langset = set(langs) | {"*"}
    threshold = RANK.get(min_severity, 1)
    findings: List[Finding] = []

    for path in _files(root):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = rel_posix(path, root)
        flang = lang_mod.lang_of(path) or "*"

        if SECRET_FILES.search(rel) and not rel.endswith(".example"):
            findings.append(Finding("secret-file", HIGH, rel, 0,
                                    "A secret-bearing file is in the repository",
                                    "Add it to .gitignore and remove it from history.", rel))
            continue

        raw_lines = text.splitlines()
        code_lines = blank_strings(text, flang).splitlines()
        # A marker suppresses the next *code* line, however many comment lines sit
        # between: `# samhati:ignore rule — reason` is often two lines of explanation.
        ignored: Dict[int, set] = {}
        pending: Optional[set] = None
        for idx, raw in enumerate(raw_lines, 1):
            m = IGNORE.search(raw)
            if m:
                names = {x.strip() for x in (m.group(1) or "").replace(" ", ",").split(",") if x.strip()}
                pending = names or {"*"}
                continue
            stripped = raw.strip()
            if pending is not None and stripped and not stripped.startswith(("#", "//", "*", "/*")):
                ignored.setdefault(idx, set()).update(pending)
                pending = None

        is_doc = path.suffix.lower() in (".md", ".mdx", ".rst", ".txt")
        for rule_id, severity, rule_langs, rx, message, fix in RULES:
            if RANK[severity] < threshold:
                continue
            # Documentation quotes dangerous code on purpose. Only secrets are worth
            # reporting in prose; `chmod 777` in a README is an example, not a defect.
            if is_doc and rule_id not in RAW_RULES:
                continue
            # a rule written for JavaScript applies to TypeScript, and one for C to C++
            if rule_langs != "*" and rule_langs not in lang_mod.family(flang):
                continue
            if rule_id == "unpinned-dependency" and path.name not in (
                    "requirements.txt", "requirements-dev.txt", "package.json"):
                continue
            if rule_langs != "*" and flang not in langset:
                continue
            lines = raw_lines if rule_id in RAW_RULES else code_lines
            for n, line in enumerate(lines, 1):
                if len(line) > 4000:
                    continue
                skip = ignored.get(n)
                if skip and ("*" in skip or rule_id in skip):
                    continue
                m = rx.search(line)
                if not m:
                    continue
                if rule_id == "secret-assignment":
                    value = m.group(1) if m.groups() else ""
                    if PLACEHOLDER.match(value.strip()) or entropy(value) < 2.5:
                        continue
                if rule_id == "js-innerhtml":
                    # `innerHTML = ''` and `innerHTML = 'static'` are not XSS; a value is.
                    # The check needs the raw line, because the string contents are blanked
                    # for matching — and it needs to be inside this loop, where n is this n.
                    raw = raw_lines[n - 1] if n - 1 < len(raw_lines) else line
                    rest = re.sub(r"^.*?innerHTML\s*=\s*", "", raw, count=1).strip()
                    if rest in ("", ";") or PLAIN_LITERAL.match(rest):
                        continue
                shown = raw_lines[n - 1] if n - 1 < len(raw_lines) else line
                findings.append(Finding(rule_id, severity, rel, n, message, fix, _mask(shown.strip())))
                if len(findings) >= limit:
                    return _collapse_counts(findings)
    return _collapse_counts(findings)


LOCKFILES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "npm-shrinkwrap.json",
    "cargo.lock", "poetry.lock", "pipfile.lock", "composer.lock", "go.sum",
    "gemfile.lock", "uv.lock", "bun.lockb", "deno.lock", "mix.lock", "pubspec.lock",
}

#: a value that is a digest, not a secret: npm integrity, SRI, content hashes
DIGEST_PREFIX = re.compile(r"^(?:sha(?:1|256|384|512)-|md5-|blake[23]-)", re.I)


def high_entropy_strings(root: Optional[Path] = None, threshold: float = 4.2,
                         min_len: int = 24, limit: int = 40) -> List[Finding]:
    """Catch secrets no pattern knows: long, random-looking literals near a sensitive name."""
    root = Path(root or Path.cwd())
    out: List[Finding] = []
    quoted = re.compile(r"""['"]([A-Za-z0-9+/=_\-]{%d,})['"]""" % min_len)
    for path in _files(root, limit=1500):
        # A lockfile is made of hashes. Reporting its integrity digests as secrets is
        # 40 findings that mean nothing — package-lock.json alone produced exactly that.
        if path.suffix.lower() in (".lock", ".svg", ".min.js", ".map") \
                or path.name.lower() in LOCKFILES:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not re.search(r"(?i)(key|token|secret|passw|credential|auth)", text):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for m in quoted.finditer(line):
                value = m.group(1)
                if DIGEST_PREFIX.match(value):
                    continue          # an integrity hash, not a credential
                if entropy(value) >= threshold:
                    out.append(Finding("secret-high-entropy", MEDIUM,
                                       rel_posix(path, root), n,
                                       "A long high-entropy literal near a credential name",
                                       "Confirm it is not a secret; if it is, move it to the environment.",
                                       _mask(value)))
                    if len(out) >= limit:
                        return out
    return out


#: Rules where the count is the signal, not each occurrence. `unsafe` in a Win32 wrapper
#: is a fact about the file — 82 identical lines say less than "40 blocks in lib.rs".
COUNT_ONCE = {"rust-unsafe"}


def _collapse_counts(findings: List[Finding]) -> List[Finding]:
    counted: Dict[tuple, int] = {}
    first: Dict[tuple, Finding] = {}
    out: List[Finding] = []
    for f in findings:
        if f.rule not in COUNT_ONCE:
            out.append(f)
            continue
        key = (f.rule, f.file)
        counted[key] = counted.get(key, 0) + 1
        first.setdefault(key, f)
    for key, count in counted.items():
        finding = first[key]
        if count > 1:
            finding.message = "%s (%d blocks in this file)" % (finding.message, count)
        out.append(finding)
    out.sort(key=lambda f: (f.file, f.line))
    return out


#: a quoted string with no interpolation, and nothing after it but an optional semicolon
PLAIN_LITERAL = re.compile(r"""(['"])(?:(?!\1).)*\1\s*;?\s*$""")

FIXTURE = re.compile(r"(?:^|/)(?:tests?|spec|__tests__|fixtures?|testdata)/|(?:^|/)test_[^/]*$", re.I)


def report(findings: Sequence[Finding], limit: int = 40) -> str:
    if not findings:
        return "no findings"
    # A test file that contains `eval(x)` on purpose is not the same finding as
    # `eval(x)` in production code. Separate them rather than crying wolf.
    source = [f for f in findings if not FIXTURE.search(f.file or "")]
    fixtures = [f for f in findings if FIXTURE.search(f.file or "")]
    counts = {HIGH: 0, MEDIUM: 0, LOW: 0}
    for f in source:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    head = "%d finding(s) in source: %d high, %d medium, %d low" % (
        len(source), counts[HIGH], counts[MEDIUM], counts[LOW])
    if len(source) > 20:
        # Past twenty findings the list stops being readable and starts being a wall.
        # Show the shape first: which rule, in which directory.
        by_rule: Dict[str, int] = {}
        by_dir: Dict[str, int] = {}
        for f in source:
            by_rule[f.rule] = by_rule.get(f.rule, 0) + 1
            directory = str(Path(f.file or "").parent) or "."
            by_dir[directory] = by_dir.get(directory, 0) + 1
        lines = ["  %-28s %d" % (rule, count)
                 for rule, count in sorted(by_rule.items(), key=lambda kv: -kv[1])[:6]]
        lines.append("")
        lines += ["  %-28s %d" % (directory, count)
                  for directory, count in sorted(by_dir.items(), key=lambda kv: -kv[1])[:4]]
        lines.append("")
        lines.append("(top 8 below; the rest with --json)")
        head += "\n" + "\n".join(lines)
    if fixtures:
        head += "  (+%d in tests/fixtures — usually deliberate)" % len(fixtures)
    ordered = sorted(source, key=lambda f: (-RANK.get(f.severity, 0), f.file, f.line))
    # Past twenty findings the shape above has already said what there is to say; the
    # detail is there for --json, not for a terminal that scrolls.
    detail_limit = 8 if len(source) > 20 else limit
    rows = [head, ""]
    for f in ordered[:detail_limit]:
        rows.append(f.one_line())          # already includes the quoted line
    if len(ordered) > detail_limit:
        rows.append("... and %d more in source (--json for all)" % (len(ordered) - detail_limit))
    rows.append("")
    rows.append("Heuristic scan, not a penetration test. Every finding quotes the line it came from.")
    return "\n".join(rows)


def gate(findings: Sequence[Finding], fail_on: str = HIGH) -> bool:
    """True when the run should fail: a finding at or above `fail_on` exists."""
    threshold = RANK.get(fail_on, 3)
    return any(RANK.get(f.severity, 0) >= threshold for f in findings)


def to_json(findings: Sequence[Finding]) -> str:
    return json.dumps([f.as_dict() for f in findings], indent=2)
