"""Facts about a code change, and evidence from the project's own checks.

python verify.py REPO [--base REF]                 describe the change; runs no project code
python verify.py REPO --run [tests lint types build]   run the project's checks and record the results
python verify.py REPO --cmd "NAME=COMMAND"         run any other command the same way
"""
import argparse
import hashlib
import json
import os
import posixpath
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import defaultdict

MAX_BYTES = 1_000_000
MAX_LINE = 1000  # longer lines are minified or data
TAIL_LINES = 15
KINDS = ("tests", "lint", "types", "build")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".next", ".nuxt", ".svelte-kit"}
SKIP_WITHOUT_GIT = {"dist", "build", "out", "target", "vendor", "bin", "obj", "coverage", ".cache", ".tox", "env"}

JS = {".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte", ".astro"}
CODE = JS | {".py", ".go", ".rs", ".java", ".kt", ".cs", ".rb", ".php", ".swift", ".dart", ".scala", ".ex", ".exs",
             ".c", ".h", ".cc", ".cpp", ".hpp", ".sh", ".ps1"}

LOCKS = {  # manifest -> lockfiles that must follow it
    "package.json": ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb"),
    "pyproject.toml": ("poetry.lock", "uv.lock", "pdm.lock"), "Cargo.toml": ("Cargo.lock",),
    "go.mod": ("go.sum",), "Gemfile": ("Gemfile.lock",), "composer.json": ("composer.lock",),
}
ALL_LOCKS = {lock for locks in LOCKS.values() for lock in locks}
MANIFEST = re.compile(r"^(requirements.*\.txt|pom\.xml|build\.gradle.*|.*\.csproj)$")
TEST_FILE = re.compile(
    r"(^|/)(tests?|__tests__|specs?|e2e)/|[._-](test|spec)\.\w+$|(^|/)test_[^/]*\.py$|_test\.go$|Tests?\.(java|kt|cs)$")
MIGRATION = re.compile(r"(^|/)(migrations?|migrate|alembic/versions)/")
SCHEMA = re.compile(r"\.prisma$|(^|/)models?(\.py$|/[^/]+\.py$)|(^|/)schema\.[jt]s$")
API = re.compile(r"(^|/)(api|routes?|routers?|controllers?|endpoints?)/|(^|/)(routes|urls|views)\.\w+$|"
                 r"(openapi|swagger)[^/]*$|\.(graphql|gql|proto)$", re.I)
GENERATED = re.compile(r"(^|/)(dist|build|out|coverage|\.next|__pycache__|node_modules)/|\.min\.\w+$|\.(map|pyc|tsbuildinfo)$|\.log$")

ADDED_SIGNS = [  # (label, applies to test files only / non-test only / both, pattern)
    ("skipped or focused test", True, re.compile(
        r"\b(?:it|test|describe|context|suite)\.(?:skip|only|todo)\b|\bx(?:it|describe|test)\(|\bf(?:it|describe)\(|"
        r"@pytest\.mark\.(?:skip|skipif|xfail)\b|\bpytest\.skip\(|@(?:unittest\.)?skip\w*\(|\bt\.Skip\w*\(|#\[ignore|"
        r"@Disabled\b|@Ignore\b")),
    ("check suppressed", None, re.compile(
        r"eslint-disable|@ts-(?:ignore|nocheck|expect-error)|biome-ignore|#\s*type:\s*ignore|#\s*noqa|pylint:\s*disable|"
        r"pragma:\s*no cover|istanbul ignore|c8 ignore|#!?\[allow\(|//\s*nolint|@SuppressWarnings|\bas any\b")),
    ("unfinished", None, re.compile(
        r"\b(?:TODO|FIXME|HACK|XXX)\b|\bNotImplementedError\b|\bnot (?:yet )?implemented\b|unimplemented!\(|\btodo!\(", re.I)),
    ("debug output", False, re.compile(
        r"\bconsole\.(?:log|debug)\(|^\s*debugger\b|^\s*print\(|\bbreakpoint\(\)|\bpdb\.set_trace|\bdbg!\(|\bvar_dump\(")),
    ("error swallowed", None, re.compile(
        r"\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}|\.catch\(\s*\(\w*\)\s*=>\s*(?:\{\s*\}|null|undefined)\s*\)|"
        r"^\s*except\b[^:]*:\s*(?:pass|\.\.\.)\s*$")),
]
DESTRUCTIVE = re.compile(
    r"\bDROP\s+(?:TABLE|COLUMN|DATABASE|SCHEMA|TYPE)\b|\bTRUNCATE\b|\bDELETE\s+FROM\b|\bRENAME\s+(?:TO|COLUMN)\b|"
    r"\bALTER\s+COLUMN\b|\bop\.drop_\w+|\b(?:RemoveField|DeleteModel|RenameField)\b|\bdrop(?:Table|Column)\b", re.I)
REQUIRED_COLUMN = re.compile(r"\bADD\s+(?:COLUMN\s+)?(?!.*\bDEFAULT\b).*\bNOT\s+NULL\b", re.I)

JS_EXPORT = re.compile(
    r"^\s*export\s+(?:default\s+)?(?:declare\s+)?(?:async\s+)?(?:abstract\s+)?"
    r"(?:function\*?|const|let|var|class|type|interface|enum)\s+(\w+)")
EXPORTS = {**dict.fromkeys(JS, JS_EXPORT), ".py": re.compile(r"^(?:async\s+)?(?:def|class)\s+([A-Za-z]\w*)"),
           ".go": re.compile(r"^(?:func\s+(?:\([^)]*\)\s*)?|type\s+)([A-Z]\w*)"),
           ".rs": re.compile(r"^\s*pub\s+(?:async\s+)?(?:fn|struct|enum|trait|const|type)\s+(\w+)")}
ROUTE = re.compile(
    r"(?:\b(?:app|server|fastify|routes?|\w*[rR]outer|\w*App)|@\w+)\.(?:get|post|put|patch|delete|route|websocket)"
    r"\(\s*['\"`](/[^'\"`]*)|@(?:Get|Post|Put|Patch|Delete|Request)Mapping\(\s*(?:\w+\s*=\s*)?\"([^\"]+)|"
    r"^\s*(?:re_)?path\(\s*r?['\"]([^'\"]*)")
TEST_CASE = re.compile(
    r"\b(?:it|test|describe)(?:\.\w+)?\(\s*['\"`]([^'\"`]+)|^\s*(?:async\s+)?def\s+(test_\w+)|^func\s+(Test\w+)")
ASSERTION = re.compile(r"\bassert\w*\b|\bexpect\(|\.should\b|\bt\.(?:Error|Fatal)", re.I)
COLUMN = {".prisma": re.compile(r"^\s+(\w+)\s+[A-Z]\w*"),
          ".py": re.compile(r"^\s+(\w+)\s*[:=].*\b(?:Column|mapped_column|\w*Field|ForeignKey)\(")}


def ext(path):
    return posixpath.splitext(path)[1].lower()


def is_env(path):
    name = posixpath.basename(path).lower()
    return name.startswith(".env") or name.endswith(".env")


def read(path):
    """Text, or None when the file is binary, too large or unreadable."""
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        return None
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):  # PowerShell writes UTF-16 by default
        return data.decode("utf-16", "replace")
    return None if b"\0" in data[:8192] else data.decode("utf-8-sig", "replace")


# ---------- git ----------

class GitError(Exception):
    pass


def git(root, *args, stdin=None):
    # A repo's own config can name programs git would run (fsmonitor, external diff): switch them off.
    try:
        result = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false", "-C", root, *args],
            capture_output=True, input=stdin, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    except OSError as error:
        raise GitError(f"git could not start: {error}")
    if result.returncode:
        raise GitError(result.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return result.stdout.decode("utf-8", "surrogateescape")


def commit(root, ref):
    try:
        return git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}").strip()
    except GitError:
        return None


def default_base(root):
    """Where this branch left the main branch, else the last commit, else the empty tree."""
    head = commit(root, "HEAD")
    if not head:
        return git(root, "hash-object", "-t", "tree", "--stdin", stdin=b"").strip(), "the empty repository"
    for name in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
        if commit(root, name):
            try:
                base = git(root, "merge-base", name, "HEAD").strip()
            except GitError:  # unrelated histories
                continue
            return base, "the last commit" if base == head else f"where this branch left {name}"
    return head, "the last commit"


def untracked(root):
    return [f for f in git(root, "ls-files", "-oz", "--exclude-standard").split("\0")
            if f and os.path.isfile(os.path.join(root, f)) and not os.path.islink(os.path.join(root, f))]


def snapshot(root):
    """{file: content hash} of the working code, the same before and after it is committed. None without git."""
    try:
        files, changed = {}, untracked(root)
        try:
            tree = git(root, "ls-tree", "-rz", "HEAD")
        except GitError:  # no commit yet
            tree = None
        if tree is not None:
            for entry in tree.split("\0"):
                if entry:
                    meta, name = entry.split("\t", 1)
                    files[name] = meta.split()[2]
            changed += git(root, "diff", "--no-ext-diff", "--name-only", "--relative", "-z", "HEAD").split("\0")
        else:
            changed += git(root, "ls-files", "-z").split("\0")
        present = []
        for name in {c for c in changed if c}:
            files.pop(name, None)
            if os.path.isfile(os.path.join(root, name)) and not is_env(name):
                present.append(name)
        if present:
            listing = "\n".join(present).encode("utf-8", "surrogateescape") + b"\n"
            files.update(zip(present, git(root, "hash-object", "--stdin-paths", stdin=listing).split()))
        return {n: h for n, h in files.items() if not is_env(n)}
    except GitError:
        return None


def fingerprint(files):
    if files is None:
        return "unavailable (not a git repository)"
    return hashlib.sha256(repr(sorted(files.items())).encode("utf-8", "surrogateescape")).hexdigest()[:12]


class Change:
    def __init__(self, path, status, old=None):
        self.path, self.status, self.old = path, status, old
        self.added, self.removed = [], []  # (line number, text)

    @property
    def is_test(self):
        return bool(TEST_FILE.search(self.path))


def parse_diff(text):
    """{path: (added, removed)}. Counts hunk lines, so content that looks like a header is not mistaken for one."""
    found, old, current, minus, plus = {}, None, None, 0, 0
    for line in text.split("\n"):
        if minus or plus:
            if line.startswith("-"):
                current[1].append((old_line, line[1:].rstrip("\r")))
                minus, old_line = minus - 1, old_line + 1
            elif line.startswith("+"):
                current[0].append((new_line, line[1:].rstrip("\r")))
                plus, new_line = plus - 1, new_line + 1
        elif line.startswith("--- "):
            old = line[4:].rstrip("\t")
        elif line.startswith("+++ "):
            new = line[4:].rstrip("\t")
            current = found.setdefault((old if new == "/dev/null" else new)[2:], ([], []))
        elif line.startswith("@@ "):
            numbers = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
            old_line, new_line = int(numbers[1]), int(numbers[3])
            minus, plus = int(numbers[2] or 1), int(numbers[4] or 1)
    return found


def changes(root, base, warn):
    found, names = {}, iter(git(root, "diff", "--no-ext-diff", "--name-status", "--relative", "-M", "-z", base).split("\0"))
    for status in names:
        if not status:
            continue
        old = next(names) if status[0] in "RC" else None
        path = next(names)
        found[path] = Change(path, status[0], old)
    # Environment files are left out here, so their content is never read.
    text = git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--relative", "-M", "-U0",
               "--src-prefix=a/", "--dst-prefix=b/", base, "--", ".",
               ":(exclude,glob)**/.env*", ":(exclude,glob)**/*.env")
    for path, (added, removed) in parse_diff(text).items():
        if path in found:
            found[path].added, found[path].removed = added, removed
    for path in untracked(root):
        found[path] = change = Change(path, "A")
        if not is_env(path):
            content = read(os.path.join(root, path))
            if content is None:
                warn.append(f"{path}: new file is binary, unreadable or over 1 MB, content not checked")
            else:
                change.added = list(enumerate(content.splitlines(), 1))
    return [found[p] for p in sorted(found)]


def list_files(root):
    try:
        names = [n for n in git(root, "ls-files", "-coz", "--exclude-standard").split("\0") if n]
    except GitError:
        names = []
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS | SKIP_WITHOUT_GIT
                       and os.path.normcase(os.path.realpath(os.path.join(folder, d)))
                       == os.path.normcase(os.path.join(folder, d))]  # not a link or junction
            names += [os.path.relpath(os.path.join(folder, f), root).replace(os.sep, "/") for f in files]
    return sorted({n for n in names if not SKIP_DIRS & set(n.split("/")) and os.path.isfile(os.path.join(root, n))})


# ---------- facts about the change ----------

def category(path):
    base = posixpath.basename(path)
    if is_env(path):
        return "environment"
    if TEST_FILE.search(path):
        return "test"
    if base in LOCKS or base in ALL_LOCKS or MANIFEST.match(base):
        return "dependency"
    if MIGRATION.search(path) or SCHEMA.search(path) or ext(path) == ".sql":
        return "database"
    if API.search(path) and ext(path) not in (".md", ".tsx", ".jsx"):
        return "API"
    if ext(path) in CODE:
        return "source"
    return "docs" if ext(path) in (".md", ".rst", ".txt") else "config and other"


def added_signs(change):
    if ext(change.path) not in CODE:
        return
    lines = [(n, t) for n, t in change.added if len(t) <= MAX_LINE]
    for index, (number, text) in enumerate(lines):
        for name, tests_only, pattern in ADDED_SIGNS:
            match = pattern.search(text)
            if match and tests_only in (None, change.is_test):
                yield f"{change.path}:{number} {name}: {match[0].strip()[:60]}"
        following = lines[index + 1] if index + 1 < len(lines) else (0, "")
        if following[0] == number + 1 and (
                re.match(r"\s*except\b[^:]*:\s*$", text) and re.match(r"\s*(pass|\.\.\.)\s*$", following[1])
                or re.search(r"\bcatch\s*(\([^)]*\))?\s*\{\s*$", text) and re.match(r"\s*\}", following[1])):
            yield f"{change.path}:{number} error swallowed: {text.strip()[:60]}"


def exported(lines, suffix):
    found = named(lines, EXPORTS[suffix])
    for number, text in lines if suffix in JS else ():
        # shortcut: one-line lists only, add multi-line ones if they are missed in practice
        match = re.match(r"\s*export\s+(?:type\s+)?(?:\{([^}]*)\}|(\*.*?);?\s*$)", text)
        if match:
            names = [match[2]] if match[2] else [n.split(" as ")[-1].strip() for n in match[1].split(",")]
            found.update({name: (number, name) for name in names if name})
    return found


def named(lines, pattern):
    """{captured name: (line number, text)} for the lines that match."""
    found = {}
    for number, text in lines:
        match = pattern.search(text) if len(text) <= MAX_LINE else None
        if match:
            found[next(filter(None, match.groups()), "/")] = (number, text.strip())
    return found


def removals(changed):
    """What callers, clients or test coverage may have lost. Line numbers are from the old version."""
    added_exports, added_routes, added_tests = {}, set(), set()
    for change in changed:
        if ext(change.path) in EXPORTS and not change.is_test:
            added_exports.update(dict.fromkeys(exported(change.added, ext(change.path)), change.path))
        added_routes |= set(named(change.added, ROUTE))
        added_tests |= set(named(change.added, TEST_CASE))
    for change in changed:
        path, suffix = change.old or change.path, ext(change.path)
        if change.is_test:
            if change.status == "D":
                yield f"deleted test file {change.path}"
                continue
            for name, (number, _) in named(change.removed, TEST_CASE).items():
                if name not in added_tests:
                    yield f"{path}:{number} removed test '{name}'"
            lost = sum(bool(ASSERTION.search(t)) for _, t in change.removed) \
                - sum(bool(ASSERTION.search(t)) for _, t in change.added)
            if lost > 0:
                yield f"{change.path}: {lost} fewer assertion{'s' if lost > 1 else ''}"
            continue
        if suffix in EXPORTS:
            here = exported(change.added, suffix)
            for name, (number, text) in exported(change.removed, suffix).items():
                if name in here:
                    if here[name][1] != text:
                        yield f"{path}:{number} changed export {name}: check its callers"
                elif name in added_exports:
                    yield f"{path}:{number} moved export {name} to {added_exports[name]}"
                else:
                    yield f"{path}:{number} removed export {name}"
        if suffix in CODE:
            for name, (number, _) in named(change.removed, ROUTE).items():
                if name not in added_routes:
                    yield f"{path}:{number} removed route {name}"
        if suffix in COLUMN:
            here = named(change.added, COLUMN[suffix])
            for name, (number, _) in named(change.removed, COLUMN[suffix]).items():
                if name not in here:
                    yield f"{path}:{number} removed column {name}"


def compatibility(changed, files):
    paths = {c.path for c in changed}
    for change in changed:
        path, base = change.path, posixpath.basename(change.path)
        if is_env(path):
            yield f"{path}: environment file is part of this change; make sure no secrets are being committed"
        if MIGRATION.search(path) or ext(path) == ".sql":
            for number, text in change.added:
                match = DESTRUCTIVE.search(text)
                if match:
                    yield f"{path}:{number} destructive or breaking SQL: {match[0]}"
                elif REQUIRED_COLUMN.search(text):
                    yield f"{path}:{number} required column without a default: fails on tables that have rows"
        if MIGRATION.search(path) and change.status != "A" and base != "__init__.py":
            yield f"existing migration {'deleted' if change.status == 'D' else 'edited'}: {path}"
        if base in LOCKS and change.status != "D":
            lines = [t for _, t in change.added + change.removed]
            if base == "package.json":
                version = r'^\s*"(?!version")[@\w/.-]+"\s*:\s*"(?:[\^~<>=]*\d|workspace:|latest|\*|git|file:|npm:)'
                lines = [t for t in lines if re.search(version, t)]
            folder = posixpath.dirname(path)
            locks = {posixpath.join(f, lock) for lock in LOCKS[base] for f in {folder, ""}}
            if lines and locks & set(files) and not locks & paths:
                yield f"{path}: dependencies changed but the lockfile did not"
    schema = [c.path for c in changed if SCHEMA.search(c.path) and (c.added or c.removed)]
    if schema and any(MIGRATION.search(f) for f in files) \
            and not any(MIGRATION.search(c.path) and c.status == "A" for c in changed):
        yield f"{', '.join(schema[:5])}: schema changed but there is no new migration"


def stem(path):
    parts = path.split("/")
    name = re.sub(r"^test_|([._-](test|spec)|Tests?)$", "", posixpath.splitext(parts[-1])[0])
    if name in ("index", "__init__", "route", "page", "mod", "main") and len(parts) > 1:
        name = parts[-2]
    return name.lower()


def coverage_gaps(changed, files):
    tests = defaultdict(list)
    for name in files:
        if TEST_FILE.search(name) and ext(name) in CODE:
            tests[stem(name)].append(name)
    touched = {c.path for c in changed}
    for change in changed:
        if ext(change.path) not in CODE or change.is_test or change.status == "D" or not change.added \
                or GENERATED.search(change.path) or MIGRATION.search(change.path):
            continue
        related = tests.get(stem(change.path), [])
        if not related:
            yield f"{change.path}: no test file named after it"
        elif not touched & set(related):
            yield f"{change.path}: {related[0]} exists but was not changed"


def unnecessary(changed):
    paths = {c.path for c in changed}
    for change in changed:
        def squeezed(lines):
            return "".join("".join(t.split()) for _, t in lines)
        base = posixpath.basename(change.path)
        if GENERATED.search(change.path):
            yield f"{change.path}: looks generated"
        elif change.status == "M" and (change.added or change.removed) and squeezed(change.added) == squeezed(change.removed):
            yield f"{change.path}: whitespace only" + (" (indentation can change Python)" if ext(change.path) == ".py" else "")
        elif base in ALL_LOCKS and not any(posixpath.basename(p) in LOCKS for p in paths):
            yield f"{change.path}: lockfile changed but no manifest did"


# ---------- checks ----------

class Check:
    def __init__(self, kind, command, folder="", source="", reason=None, blocked=None):
        self.kind, self.command, self.folder, self.source = kind, command, folder, source
        self.reason = reason  # why it is not run by default
        self.blocked = blocked  # why it cannot start

    def __str__(self):
        text = self.command if isinstance(self.command, str) else " ".join(self.command)
        return text + (f" (in {self.folder})" if self.folder else "")


SCRIPT_KINDS = {"test": "tests", "test:unit": "tests", "unit": "tests", "lint": "lint", "typecheck": "types",
                "type-check": "types", "check-types": "types", "types": "types", "tsc": "types", "build": "build"}
RISKY = re.compile(
    r"--fix\b(?!-dry-run)|--write\b|--watch(?:All)?\b(?!=false)|\b(?:prettier|tsc)\b[^;&|]*\s-w\b|\bdrizzle-kit (?:push|migrate|drop)\b|\bdeploy|\bpublish\b|\bmigrate\b|\bdb[: ]\w+|\breset\b|\bcap sync\b|\bgit (?:push|commit)\b|"
    r"\b(?:npm|pnpm|yarn|bun) (?:i|ci|install|add)\b|\bdocker\b|\bcurl\b|\bssh\b", re.I)


def expand(name, scripts, seen=()):
    """A package script plus the scripts it calls and its pre/post hooks, so hidden side effects show."""
    if name in seen or name not in scripts:
        return ""
    seen = (*seen, name)
    body = str(scripts[name])
    called = re.findall(r"\b(?:npm|pnpm|yarn|bun)(?: run)?(?: -\S+)* ([\w:.-]+)", body)
    return " ; ".join([body, *(expand(n, scripts, seen) for n in [f"pre{name}", f"post{name}", *called])])


def node_checks(root, name, files, warn):
    folder = posixpath.dirname(name)
    try:
        data = json.loads(read(os.path.join(root, name)) or "")
        scripts = data.get("scripts") or {}
        deps = {**(data.get("dependencies") or {}), **(data.get("devDependencies") or {})}
        scripts.items()
    except (ValueError, AttributeError, TypeError) as error:
        warn.append(f"{name}: could not be parsed ({error}), its checks are missing")
        return
    above = [folder]
    while above[-1]:
        above.append(posixpath.dirname(above[-1]))
    manager = next((m for f in above for lock, m in (
        ("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun"), ("bun.lockb", "bun"),
        ("package-lock.json", "npm")) if posixpath.join(f, lock) in files), "npm")
    blocked = None
    if deps and not any(os.path.isdir(os.path.join(root, f, "node_modules")) for f in above):
        blocked = "node_modules is missing: dependencies must be installed first"
    kinds = set()
    for script, body in scripts.items():
        kind = SCRIPT_KINDS.get(script)
        extra = not kind and re.match(r"(test|lint|check|e2e|type)\b", script)
        if not (kind or extra) or "no test specified" in str(body):
            continue
        reason = "not a standard check name; it may need services or a browser" if extra else None
        risky = RISKY.search(expand(script, scripts))
        if risky:
            reason = f"it would do more than check: '{risky[0]}'"
        kinds.add(kind)
        yield Check(kind or "tests", [manager, "run", script], folder, f"{name} scripts.{script}", reason, blocked)
    config = posixpath.join(folder, "tsconfig.json")
    if "types" not in kinds and config in files and "typescript" in deps:
        references = '"references"' in (read(os.path.join(root, config)) or "")
        yield Check("types", ["npx", "--no-install", "tsc", "--noEmit"], folder, config,
                    "the config uses project references, so this would check nothing; use tsc -b" if references else None,
                    blocked)


def python_checks(root, files):
    sources = [f for f in files if ext(f) == ".py"]
    tests = [f for f in sources if re.search(r"(^|/)(test_[^/]*|[^/]*_test)\.py$", f)]
    markers = ("pyproject.toml", "setup.cfg", "setup.py", "tox.ini", "pytest.ini", "mypy.ini", ".flake8", "ruff.toml",
               ".ruff.toml", "conftest.py")
    projects = {posixpath.dirname(f) for f in files
                if posixpath.basename(f) in markers or re.match(r"requirements.*\.txt$", posixpath.basename(f))}

    def owner(path):
        folder = posixpath.dirname(path)
        while folder and folder not in projects:
            folder = posixpath.dirname(folder)
        return folder

    owned = defaultdict(list)
    for test in tests:
        owned[owner(test)].append(test)
    for folder in sorted({owner(f) for f in sources}):
        def text(name):
            path = posixpath.join(folder, name)
            return (read(os.path.join(root, path)) or "") if path in files else ""
        local = [posixpath.join(folder, v, p) for v in (".venv", "venv") for p in ("Scripts/python.exe", "bin/python")]
        python = next((os.path.join(root, p) for p in local if os.path.isfile(os.path.join(root, p))), "python")
        config = "\n".join(text(m) for m in markers)
        needs = "\n".join(text(f) for f in ("requirements.txt", "requirements-dev.txt", "dev-requirements.txt"))
        if owned[folder]:
            uses_pytest = re.search(r"\bpytest\b", config + needs) or any(
                posixpath.basename(f) == "conftest.py" for f in files) or any(
                re.search(r"^\s*(import|from) pytest\b", read(os.path.join(root, t)) or "", re.M) for t in owned[folder])
            if uses_pytest:
                yield Check("tests", [python, "-m", "pytest", "-p", "no:cacheprovider"], folder, "pytest is used by this project")
            else:
                for place in sorted({posixpath.dirname(t) for t in owned[folder]}):
                    start = posixpath.relpath(place or ".", folder or ".")
                    top = ["-t", "."] if posixpath.join(place, "__init__.py") in files else []
                    pattern = ["-p", "*test*.py"]
                    yield Check("tests", [python, "-m", "unittest", "discover", "-s", start, *pattern, *top], folder,
                                f"test files in {place or 'the root folder'}")
        if "[tool.ruff" in config or text("ruff.toml") or text(".ruff.toml"):
            yield Check("lint", [python, "-m", "ruff", "check", "--no-fix", "--no-cache", "."], folder, "ruff config")
        if "[flake8]" in config:
            yield Check("lint", [python, "-m", "flake8", "."], folder, "flake8 config")
        if "[tool.mypy" in config or "[mypy" in config:
            yield Check("types", [python, "-m", "mypy", "--cache-dir", os.devnull, "."], folder, "mypy config")


def discover(root, files, warn):
    known, checks = set(files), []
    for name in files:
        folder, base = posixpath.split(name)
        if base == "package.json":
            checks += node_checks(root, name, known, warn)
        elif base == "go.mod":
            checks += [Check("tests", ["go", "test", "./..."], folder, name), Check("lint", ["go", "vet", "./..."], folder, name),
                       Check("build", ["go", "build", "-o", os.devnull, "./..."], folder, name)]
        elif base == "Cargo.toml" and not any(  # a workspace root covers its members
                f"{parent}Cargo.toml" in known for parent in
                ["/".join(folder.split("/")[:i]) + ("/" if i else "") for i in range(len(folder.split("/")))] if folder):
            checks += [Check("tests", ["cargo", "test"], folder, name), Check("types", ["cargo", "check"], folder, name)]
    checks += python_checks(root, known)
    return sorted(checks, key=lambda c: (KINDS.index(c.kind), c.folder))


NO_TESTS = re.compile(
    r"no tests? (?:files? )?(?:were )?(?:found|ran|run|collected)|\bno test files\b|\bran 0 tests\b|\b0 passing\b|collected 0 items|"
    r"\btests:?\s+0 total\b|\brunning 0 tests\b|\b0 passed\b|\btests 0\b|"
    r"\bno tests to run\b|\b0 selected\b|\b0 examples\b|\b(\d+) examples,.*\b\1 pending|\btests run: (\d+),.*\bskipped: \2\b", re.I)
SOME_TESTS = re.compile(
    r"\b[1-9]\d* (?:tests? )?(?:passed|passing|pass|failed|failing)\b|\bran [1-9]\d* tests?\b|"
    r"\b(?:pass|fail)(?:ed)?:? +[1-9]|^ok\s(?!.*no tests to run)|\bOK \([1-9]\d* tests?\b|"
    r"\b(?!(\d+) examples?,.*\b\1 pending)[1-9]\d* examples?,|\btests run: (?!(\d+),.*\bskipped: \2\b)[1-9]", re.I | re.M)
TEST_FILE_COUNT = re.compile(r"^\s*Test (?:Files|Suites):? .*$", re.M)  # vitest and jest also count files
ERRORS = re.compile(r"\b[1-9]\d* errors?\b")
SKIPPED = re.compile(r"\b([1-9]\d*) (?:skipped|ignored|todo)\b|\bskipped[= ]([1-9]\d*)", re.I)
NOT_STARTED = re.compile(r"is not recognized as an internal or external command|: command not found|No module named (?:pytest|ruff|mypy|flake8)\b")

OFFLINE = re.compile(r"module lookup disabled by GOPROXY=off|\bin offline mode\b|--offline was specified|"
                     r"run without the offline flag|without `?--offline", re.I)


def kill_tree(process):
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
    else:
        with_group = getattr(os, "killpg")
        try:
            with_group(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait()


def execute(check, root, log, timeout):
    """(result, exit code, seconds, output, notes)"""
    if check.blocked:
        return "COULD NOT START", None, 0, "", [check.blocked]
    command, shell = check.command, isinstance(check.command, str)
    if not shell:
        # Windows: npm.cmd must win over the Unix script "npm" beside it, which cannot be started.
        names = [command[0] + e for e in (".exe", ".cmd", ".bat")] if os.name == "nt" else []
        program = next(filter(None, map(shutil.which, [*names, command[0]])), None)
        if not program:
            return "COULD NOT START", None, 0, "", [f"{command[0]} is not installed"]
        command = [program, *command[1:]]
    env = {**os.environ, "CI": "1", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
           "CARGO_NET_OFFLINE": "true", "GOPROXY": "off", "GOTOOLCHAIN": "local"}  # a check must not download packages
    started, late = time.time(), False
    with open(log, "wb") as output:
        try:
            process = subprocess.Popen(command, cwd=os.path.join(root, check.folder), shell=shell, stdin=subprocess.DEVNULL,
                                       stdout=output, stderr=subprocess.STDOUT, env=env, start_new_session=os.name != "nt")
        except OSError as error:
            return "COULD NOT START", None, 0, "", [str(error)]
        try:
            code = process.wait(timeout)
        except subprocess.TimeoutExpired:
            late, code = True, None
            kill_tree(process)
        except BaseException:  # Ctrl+C must not leave the check running
            kill_tree(process)
            raise
    seconds = time.time() - started
    with open(log, "rb") as handle:
        text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", handle.read().decode("utf-8", "replace"))
    notes = []
    if late:
        return "TIMEOUT", None, seconds, text, [f"stopped after {timeout} seconds"]
    if code and OFFLINE.search(text):
        return "COULD NOT START", code, seconds, text, ["its packages are not downloaded, and checks may not download them"]
    if code and (code in (127, 9009) or NOT_STARTED.search(text)):
        return "COULD NOT START", code, seconds, text, ["the tool it needs is not installed"]
    result, more = judge(check.kind, code, text)
    return result, code, seconds, text, notes + more


def judge(kind, code, text):
    """(result, notes) for a check that ran to the end. Exit code 0 is not a pass when no test ran."""
    result, notes = "FAIL" if code else "PASS", []
    if kind == "tests":
        skipped = sum(int(a or b) for a, b in SKIPPED.findall(TEST_FILE_COUNT.sub("", text)))
        unit = re.search(r"\bRan (\d+) tests?\b", text)
        some = SOME_TESTS.search(text) and not (unit and skipped and int(unit[1]) == skipped)
        if not some and (NO_TESTS.search(text) or skipped) and not (code and ERRORS.search(text)):
            result = "NO TESTS RAN"
        elif not some and result == "PASS":
            notes.append("could not tell how many tests ran: read the log")
        if skipped:
            notes.append(f"{skipped} skipped")
    return result, notes


def run_checks(root, checks, skipped, timeout):
    folder = tempfile.mkdtemp(prefix="code-verify-")
    before = snapshot(root)
    print("# Evidence")
    print(f"\nCode fingerprint: {fingerprint(before)}")
    print("This evidence counts only while the fingerprint stays the same. Checks ran with CI=1.")
    passed = 0
    for number, check in enumerate(checks, 1):
        log = os.path.join(folder, f"{number}-{re.sub(r'[^A-Za-z0-9_-]', '_', check.kind)}.log")
        result, code, seconds, text, notes = execute(check, root, log, timeout)
        after = snapshot(root)
        if before is not None and after is not None and after != before:
            touched = sorted(n for n in {*before, *after} if before.get(n) != after.get(n))
            notes.append(f"changed files while running: {', '.join(touched[:10])}")
            before = after
        passed += result == "PASS"
        print(f"\n## {check.kind}: {result}")
        print(f"- command: {check}")
        if check.source:
            print(f"- from: {check.source}")
        print(f"- {'no exit code' if code is None else f'exit {code}'}, {seconds:.1f}s")
        for note in notes:
            print(f"- note: {note}")
        if os.path.exists(log):
            print(f"- log: {log}")
        tail = [line[:300] for line in text.splitlines() if line.strip()][-TAIL_LINES:]
        if tail:
            print("- last lines:")
            print("\n".join(f"    {line}" for line in tail))
    print(f"\n## Summary\n{passed} of {len(checks)} checks passed." if checks else "\n## Summary\nNo checks were run.")
    if checks and before is not None:
        print(f"Code fingerprint afterwards: {fingerprint(before)}")
    for check in skipped:
        print(f"- not run: {check}: {check.reason}")
    return 0 if checks and passed == len(checks) else 1


# ---------- output ----------

def section(title, items, limit=40):
    items = list(items)
    print(f"\n## {title} ({len(items)})")
    for item in items[:limit]:
        print(f"- {item}")
    if len(items) > limit:
        print(f"- ... {len(items) - limit} more not shown")
    if not items:
        print("none found")


def describe(root, base, reason, files, checks, warn):
    changed = changes(root, base, warn)
    top = git(root, "rev-parse", "--show-toplevel").strip()
    if os.path.normcase(os.path.realpath(top)) != os.path.normcase(root):
        warn.append(f"only changes inside this folder are shown; the repository root is {top}")
    print(f"# Change in {os.path.basename(root)}: {len(changed)} files")
    print(f"\nCompared with {base[:10]} ({reason}), including uncommitted and new files.")
    print(f"Code fingerprint: {fingerprint(snapshot(root))}")
    if not changed:
        print("\nNo changes found. To check committed work, pass --base, for example --base HEAD~1.")
    print("\nPattern matches are leads to confirm by reading, not proof. An empty section is not proof of absence.")
    names = {"A": "new", "D": "deleted", "R": "renamed", "M": "edited"}
    section("Changed files", (f"[{category(c.path)}] {c.path} ({names.get(c.status, c.status)}, "
                              f"+{len(c.added)} -{len(c.removed)})" for c in changed), 80)
    section("Warning signs in added lines", sorted(
        (s for c in changed for s in added_signs(c)), key=lambda s: " debug output: " in s), 50)  # noisiest last
    section("Removed or changed for callers and tests (old line numbers)", removals(changed), 50)
    section("Compatibility", compatibility(changed, files), 30)
    section("Coverage gaps (matched by file name only)", coverage_gaps(changed, files), 30)
    section("Possibly unnecessary", unnecessary(changed), 30)
    section("Checks available (nothing has been run yet)", (
        f"{'not run by default: ' if c.reason else c.kind + ': '}{c} [{c.source}]"
        + (f" because {c.reason}" if c.reason else "") + (f" BLOCKED: {c.blocked}" if c.blocked else "") for c in checks))
    unknown = sorted({ext(c.path) for c in changed if c.status != "D"} & CODE - JS - {".py", ".go", ".rs"})
    if unknown:
        warn.append(f"no checks are known for {', '.join(unknown)} files: find the project's own command and run it with --cmd")
    section("Skipped or incomplete", warn, 25)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("repo")
    parser.add_argument("--base", help="compare with this commit or branch")
    parser.add_argument("--run", nargs="*", choices=KINDS, metavar="KIND", help="tests, lint, types, build; default all")
    parser.add_argument("--cmd", action="append", default=[], metavar="NAME=COMMAND", help="also run this command")
    parser.add_argument("--timeout", type=int, default=300, help="seconds allowed per check (default 300)")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)  # keep results if stopped midway

    root = os.path.realpath(args.repo)
    if not os.path.isdir(root):
        parser.error(f"not a folder: {args.repo}")
    extra = []
    for item in args.cmd:
        name, equals, command = item.partition("=")
        if not (name.strip() and equals and command.strip()):
            parser.error(f"--cmd needs NAME=COMMAND, got: {item}")
        extra.append(Check(name.strip(), command.strip()))
    warn, files = [], list_files(root)
    checks = discover(root, files, warn)

    if args.run is not None or extra:
        wanted = [c for c in checks if c.kind in (args.run or KINDS)] if args.run is not None else []
        ready = [c for c in wanted if not c.reason] + extra
        if not ready:
            print("No checks to run were found. Use --cmd NAME=COMMAND to run one.\n")
        code = run_checks(root, ready, [c for c in wanted if c.reason], args.timeout)
        if warn:
            section("Skipped or incomplete", warn, 25)
        return code

    try:
        if not args.base:
            base, reason = default_base(root)
        else:
            base, reason = commit(root, args.base), args.base
            if not base:
                parser.error(f"not a commit or branch: {args.base}")
        describe(root, base, reason, files, checks, warn)
    except GitError as error:
        parser.error(f"{error}\nDescribing a change needs git. --run and --cmd work without it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
