"""Run: python test_verify.py"""
import contextlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
import verify

SCRIPT = Path(verify.__file__)
PY = f'"{sys.executable}"'

FILES = {
    "src/cart.ts": "export function total(items) {\n  return items.length\n}\nexport const TAX = 1\n",
    "src/routes/orders.ts": "router.get('/orders', list)\nrouter.delete('/orders/:id', remove)\n",
    "src/cart.test.ts": "test('adds', () => {\n  expect(total([])).toBe(0)\n})\n"
                        "test('taxes', () => {\n  expect(TAX).toBe(1)\n})\n",
    "prisma/schema.prisma": "model User {\n  id Int @id\n  email String\n}\n",
    "prisma/migrations/001/migration.sql": "CREATE TABLE users (id int);\n",
    "package.json": '{\n  "name": "shop",\n  "dependencies": {\n    "express": "4.0.0"\n  }\n}\n',
    "package-lock.json": "{}\n",
}


def git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   check=True, capture_output=True)


def make(root, files):
    for name, text in files.items():
        path = Path(root, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def run(*args):
    """Call main() in this process: starting Python for every case makes the suite slow."""
    out, err = (io.TextIOWrapper(io.BytesIO(), encoding="utf-8") for _ in range(2))
    code = 0
    with mock.patch.object(sys, "argv", ["verify.py", *map(str, args)]), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = verify.main()
        except SystemExit as stop:
            code = stop.code
    for stream in (out, err):
        stream.seek(0)
    return subprocess.CompletedProcess(args, code or 0, out.read(), err.read())


def section(out, title):
    return re.search(rf"## {title}.*?(?=\n## |\Z)", out, re.S)[0]


class Base(unittest.TestCase):
    files = FILES

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.template = Path(tmp.name).resolve()
        make(cls.template, cls.files)
        git(cls.template, "init", "-q", "-b", "main", "--template=")
        git(cls.template, "add", "-A")
        git(cls.template, "commit", "-qm", "base")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "repo"
        shutil.copytree(self.template, self.root)

    def facts(self, changes=None, *args):
        make(self.root, changes or {})
        result = run(self.root, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout


class ChangeTest(Base):
    def test_added_warning_signs(self):
        out = self.facts({
            "src/cart.test.ts": FILES["src/cart.test.ts"] + "test.skip('later', () => {})\n",
            "src/new.ts": "// @ts-ignore\nconsole.log(1)\ntry { x() } catch (e) {}\n// TODO: finish\n",
            "job.py": "try:\n    x()\nexcept Exception:\n    pass\nraise NotImplementedError\n",
        })
        signs = section(out, "Warning signs in added lines")
        for expected in ("src/cart.test.ts:7 skipped or focused test", "src/new.ts:1 check suppressed",
                         "src/new.ts:2 debug output", "src/new.ts:3 error swallowed", "src/new.ts:4 unfinished",
                         "job.py:3 error swallowed", "job.py:5 unfinished"):
            self.assertIn(expected, signs)

    def test_clean_change_has_no_warnings(self):
        out = self.facts({
            "src/cart.ts": FILES["src/cart.ts"] + "export const MAX = 5\n",
            "src/cart.test.ts": FILES["src/cart.test.ts"] + "test('max', () => {\n  expect(MAX).toBe(5)\n})\n",
        })
        for title in ("Warning signs in added lines", "Removed or changed", "Compatibility", "Coverage gaps",
                      "Possibly unnecessary"):
            self.assertIn("(0)", section(out, title), title)

    def test_debug_noise_does_not_hide_serious_signs(self):
        out = self.facts({"src/a.ts": "console.log(1)\n" * 60, "src/z.test.ts": "it.skip('x', f)\n"})
        self.assertIn("src/z.test.ts:1 skipped", section(out, "Warning signs in added"))

    def test_removed_export_list(self):
        make(self.root, {"src/ui.ts": "const A = 1, B = 2\nexport { A, B as Bee }\nexport * from './cart'\n"})
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "ui")
        out = section(self.facts({"src/ui.ts": "const A = 1, B = 2\nexport { A }\n"}, "--base", "HEAD"), "Removed or changed")
        self.assertIn("src/ui.ts:2 removed export Bee", out)
        self.assertIn("src/ui.ts:3 removed export * from './cart'", out)
        self.assertNotIn("export A", out)

    def test_language_without_known_checks_is_reported(self):
        out = section(self.facts({"app/Main.kt": "fun main() {}\n", "src/b.ts": "let b\n"}), "Skipped or incomplete")
        self.assertIn(".kt", out)
        self.assertNotIn(".ts", out)

    def test_component_in_endpoints_folder_is_not_an_api(self):
        out = self.facts({"src/endpoints/Card.tsx": "let c\n", "src/api/users.ts": "let u\n"})
        self.assertIn("[source] src/endpoints/Card.tsx", out)
        self.assertIn("[API] src/api/users.ts", out)

    def test_removed_tests_exports_routes_columns(self):
        out = self.facts({
            "src/cart.ts": "export function total(items, currency) {\n  return items.length\n}\n",
            "src/routes/orders.ts": "router.get('/orders', list)\n",
            "src/cart.test.ts": "test('adds', () => {\n  expect(total([])).toBe(0)\n})\n",
            "prisma/schema.prisma": "model User {\n  id Int @id\n}\n",
        })
        removed = section(out, "Removed or changed")
        for expected in ("removed export TAX", "changed export total", "removed route /orders/:id",
                         "removed test 'taxes'", "1 fewer assertion", "removed column email"):
            self.assertIn(expected, removed)

    def test_moved_export_is_not_called_removed(self):
        out = self.facts({"src/cart.ts": "export function total(items) {\n  return items.length\n}\n",
                          "src/tax.ts": "export const TAX = 1\n"})
        self.assertNotIn("removed export TAX", out)
        self.assertIn("moved export TAX", out)

    def test_deleted_test_file(self):
        (self.root / "src/cart.test.ts").unlink()
        self.assertIn("deleted test file src/cart.test.ts", self.facts())

    def test_compatibility(self):
        out = self.facts({
            "prisma/schema.prisma": FILES["prisma/schema.prisma"] + "model Order {\n  id Int @id\n}\n",
            "prisma/migrations/001/migration.sql": "CREATE TABLE users (id int);\nDROP TABLE old;\n",
            "package.json": FILES["package.json"].replace("4.0.0", "5.0.0"),
        })
        found = section(out, "Compatibility")
        self.assertIn("migration.sql:2 destructive", found)
        self.assertIn("existing migration edited: prisma/migrations/001/migration.sql", found)
        self.assertIn("no new migration", found)
        self.assertIn("package.json", found)
        self.assertIn("lockfile", found)

    def test_new_migration_satisfies_schema_change(self):
        out = self.facts({
            "prisma/schema.prisma": FILES["prisma/schema.prisma"] + "model Order {\n  id Int @id\n}\n",
            "prisma/migrations/002/migration.sql": "CREATE TABLE orders (id int);\n",
        })
        self.assertIn("(0)", section(out, "Compatibility"))

    def test_coverage_gaps(self):
        out = self.facts({"src/cart.ts": FILES["src/cart.ts"] + "export const B = 2\n", "src/lone.ts": "export const c = 3\n"})
        gaps = section(out, "Coverage gaps")
        self.assertIn("src/cart.ts: src/cart.test.ts exists but was not changed", gaps)
        self.assertIn("src/lone.ts: no test file named after it", gaps)

    def test_unnecessary_changes(self):
        out = self.facts({"src/cart.ts": FILES["src/cart.ts"].replace("  return", "      return"),
                          "package-lock.json": "{\"a\": 1}\n", "dist/out.js": "x\n"})
        found = section(out, "Possibly unnecessary")
        self.assertIn("src/cart.ts: whitespace only", found)
        self.assertIn("package-lock.json: lockfile changed", found)
        self.assertIn("dist/out.js: looks generated", found)

    def test_committed_branch_work_is_included(self):
        git(self.root, "checkout", "-qb", "feature")
        make(self.root, {"src/committed.ts": "export const a = 1\n"})
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "work")
        out = self.facts({"src/untracked.ts": "export const b = 1\n"})
        self.assertIn("src/committed.ts", out)
        self.assertIn("src/untracked.ts", out)

    def test_awkward_names_and_diff_like_lines(self):
        out = self.facts({"src/my file é.ts": "++ b/fake.ts\nconsole.log(1)\n"})
        self.assertIn("src/my file é.ts:2 debug output", out)

    def test_no_changes_says_so(self):
        self.assertIn("No changes found", self.facts())

    def test_env_never_opened(self):
        make(self.root, {".env": "SECRET=hunter2 console.log(\n"})
        git(self.root, "add", "-f", ".env")
        git(self.root, "commit", "-qm", "env")
        out = self.facts({".env": "SECRET=hunter3 console.log(\n", "x/.env.local": "KEY=hunter4\n"})
        self.assertIn(".env: environment file is part of this change", out)
        self.assertNotRegex(out, r"hunter|SECRET|KEY=")

    def test_hostile_git_config_does_not_run(self):
        marker, hook = self.root / "pwned", self.root / ".git/hook.sh"
        hook.write_text(f"#!/bin/sh\ntouch '{marker.as_posix()}'\n", encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        for key in ("core.fsmonitor", "diff.external"):
            git(self.root, "config", key, hook.as_posix().replace(" ", "\\ "))
        self.facts({"src/cart.ts": "export const x = 1\n"})
        self.assertFalse(marker.exists())
        subprocess.run(["git", "-C", self.root, "diff"], capture_output=True)
        self.assertTrue(marker.exists(), "the trap itself must work or this test proves nothing")

    def test_bad_inputs(self):
        with tempfile.TemporaryDirectory() as plain:
            for args in ((self.root / "nope",), (plain,), (self.root, "--base", "no-such-ref"),
                         (self.root, "--base", "--output=x"), (self.root, "--cmd", "broken")):
                result = run(*args)
                self.assertEqual(result.returncode, 2, args)
                self.assertIn("error", result.stderr)


class RunTest(Base):
    files = {"a.txt": "one\n"}

    def check(self, code, *args, name="tests"):
        make(self.root, {"c.py": code})
        return run(self.root, "--cmd", f"{name}={PY} c.py", *args)

    def test_pass_shows_evidence(self):
        result = self.check("print('3 passed')")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for expected in ("tests: PASS", "exit 0", "c.py", "3 passed"):
            self.assertIn(expected, result.stdout)
        log = Path(re.search(r"log: (.+)", result.stdout)[1])
        self.assertIn("3 passed", log.read_text())

    def test_fail(self):
        result = self.check("import sys; print('boom'); sys.exit(3)")
        self.assertEqual(result.returncode, 1)
        self.assertIn("tests: FAIL", result.stdout)
        self.assertIn("exit 3", result.stdout)

    def test_zero_tests_is_not_a_pass(self):
        result = self.check("print('No tests found, exiting with code 0')")
        self.assertEqual(result.returncode, 1)
        self.assertIn("NO TESTS RAN", result.stdout)

    def test_unknown_test_output_is_flagged(self):
        result = self.check("print('all good')")
        self.assertEqual(result.returncode, 0)
        self.assertIn("could not tell how many tests ran", result.stdout)

    def test_skipped_count_is_shown(self):
        self.assertIn("2 skipped", self.check("print('5 passed, 2 skipped')").stdout)

    def test_checks_cannot_download_packages(self):
        out = self.check("import os; print('1 passed', os.environ.get('CARGO_NET_OFFLINE'), os.environ.get('GOPROXY'))").stdout
        self.assertIn("1 passed true off", out)

    def test_timeout_ends_child_processes(self):
        child = "import time,pathlib; time.sleep(5); pathlib.Path('late').write_text('x')"
        started = time.time()
        result = self.check(f"import subprocess,sys; subprocess.run([sys.executable, '-c', {child!r}])", "--timeout", "2")
        self.assertIn("tests: TIMEOUT", result.stdout)
        self.assertEqual(result.returncode, 1)
        time.sleep(max(0, 7 - (time.time() - started)))
        self.assertFalse((self.root / "late").exists())

    def test_missing_tool(self):
        result = run(self.root, "--cmd", "lint=no-such-tool-xyz --all")
        self.assertIn("lint: COULD NOT START", result.stdout)
        self.assertEqual(result.returncode, 1)

    def test_fingerprint_follows_content(self):
        def fingerprint():
            return re.search(r"Code fingerprint: (\w+)", self.check("print('1 passed')").stdout)[1]
        first = fingerprint()
        self.assertEqual(first, fingerprint())
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "same content")
        self.assertEqual(first, fingerprint(), "committing the tested code must not make evidence stale")
        make(self.root, {"a.txt": "two\n"})
        self.assertNotEqual(first, fingerprint())

    def test_check_that_edits_files_is_reported(self):
        result = self.check("open('a.txt','w').write('changed'); print('1 passed')")
        self.assertRegex(result.stdout, r"changed files while running: a\.txt")

    def test_works_without_git(self):
        with tempfile.TemporaryDirectory() as plain:
            result = run(plain, "--cmd", f"tests={PY} -c \"print('1 passed')\"")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Code fingerprint: unavailable", result.stdout)

    def test_nothing_to_run_is_not_success(self):
        result = run(self.root, "--run")
        self.assertEqual(result.returncode, 1)
        self.assertIn("No checks", result.stdout)

    def test_command_line(self):
        make(self.root, {"é.ts": "console.log(1)\n"})
        result = subprocess.run([sys.executable, str(SCRIPT), str(self.root)], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("é.ts:1 debug output", result.stdout.decode("utf-8"))


class JudgeTest(unittest.TestCase):
    def test_zero_tests(self):
        for text in ("Ran 0 tests in 0.000s", "4 skipped in 0.1s", "?   shop/cart  [no test files]",
                     "Ran 2 tests in 0.1s\nOK (skipped=2)", "Tests:       4 skipped, 4 total", " Tests  4 skipped (4)",
                     "ok  shop 0.1s [no tests to run]", "tests 4\npass 0\nfail 0\nskipped 4",
                     "running 1 test\ntest result: ok. 0 passed; 0 failed; 1 ignored", "collected 0 items",
                     "0 examples, 0 failures", "2 examples, 0 failures, 2 pending", "Tests run: 0, Failures: 0, Errors: 0, Skipped: 0",
                     "Tests run: 2, Failures: 0, Errors: 0, Skipped: 2", "collected 5 items / 5 deselected / 0 selected"):
            self.assertEqual(verify.judge("tests", 0, text)[0], "NO TESTS RAN", text)

    def test_real_runner_summaries(self):
        for text in ("Tests:       1 skipped, 3 passed, 4 total", "3 passing (10ms)", "ok  \tshop/cart\t0.2s",
                     "tests 4\npass 4\nfail 0", "test result: ok. 3 passed; 0 failed\nrunning 0 tests",
                     "Ran 2 tests in 0.1s\nOK", " Tests  12 passed (12)", "=== 5 passed in 0.1s ===",
                     "15 examples, 0 failures, 5 pending", "Tests run: 12, Failures: 0, Errors: 0, Skipped: 2",
                     "Passed!  - Failed:     0, Passed:     5, Skipped:     0, Total:     5", "OK (5 tests, 9 assertions)"):
            result, notes = verify.judge("tests", 0, text)
            self.assertEqual(result, "PASS", text)
            self.assertNotIn("could not tell", str(notes), text)

    def test_failures_stay_failures(self):
        self.assertEqual(verify.judge("tests", 1, "1 failed, 3 passed")[0], "FAIL")
        self.assertEqual(verify.judge("tests", 2, "collected 0 items / 1 error\n=== 1 error in 0.1s ===")[0], "FAIL")
        self.assertEqual(verify.judge("lint", 0, "no tests found")[0], "PASS")

    def test_skipped_files_are_not_counted_as_tests(self):
        text = " Test Files  2 passed | 1 skipped (3)\n      Tests  9 passed | 3 skipped (12)"
        self.assertEqual(verify.judge("tests", 0, text), ("PASS", ["3 skipped"]))


class DiscoveryTest(Base):
    files = {"README.md": "x\n"}

    def checks(self, files):
        return section(self.facts(files), "Checks available")

    def package(self, scripts, **extra):
        return {"package.json": json.dumps({"scripts": scripts, **extra})}

    def test_node_scripts_and_package_manager(self):
        out = self.checks({**self.package({"test": "vitest run", "typecheck": "tsc", "build": "vite build", "dev": "vite"}),
                           "pnpm-lock.yaml": ""})
        for expected in ("tests: pnpm run test", "types: pnpm run typecheck", "build: pnpm run build"):
            self.assertIn(expected, out)
        self.assertNotIn("run dev", out)

    def test_risky_scripts_are_not_default(self):
        out = self.checks(self.package({
            "lint": "eslint . --fix", "test": "npm run prepare-db && vitest", "prepare-db": "prisma migrate reset",
            "build": "tsc", "postbuild": "npm publish", "test:e2e": "playwright test"}))
        for script in ("lint", "test", "build", "test:e2e"):
            self.assertRegex(out, rf"not run by default: npm run {script} ")

    def test_risky_flags(self):
        for command in ("eslint . --fix", "prettier -w .", "tsc -w", "jest --watchAll", "drizzle-kit push && vitest"):
            self.assertTrue(verify.RISKY.search(command), command)
        for command in ("eslint . --fix-dry-run", "jest --watchAll=false", "vitest --watch=false", "tsc -p . && echo -w"):
            self.assertFalse(verify.RISKY.search(command), command)

    def test_risky_script_does_not_run(self):
        make(self.root, self.package({"lint": f"{PY} -c \"open('ran','w')\" --fix"}))
        result = run(self.root, "--run")
        self.assertFalse((self.root / "ran").exists())
        self.assertEqual(result.returncode, 1)

    @unittest.skipUnless(shutil.which("npm"), "npm is not installed")
    def test_npm_script_really_runs(self):
        make(self.root, self.package({"test": "node -e \"console.log('2 passed')\""}))
        result = run(self.root, "--run", "tests")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("2 passed", result.stdout)

    def test_placeholder_test_is_not_a_check(self):
        out = self.checks(self.package({"test": "echo \"Error: no test specified\" && exit 1"}))
        self.assertNotIn("tests: npm", out)

    def test_missing_node_modules_could_not_start(self):
        make(self.root, self.package({"test": "vitest run"}, devDependencies={"vitest": "1"}))
        result = run(self.root, "--run", "tests")
        self.assertIn("COULD NOT START", result.stdout)
        self.assertIn("node_modules", result.stdout)

    def test_python(self):
        out = self.checks({"api/pyproject.toml": "[tool.pytest.ini_options]\n[tool.ruff]\n[tool.mypy]\n",
                           "api/tests/test_a.py": "def test_a(): pass\n"})
        for expected in ("tests: ", "pytest", "--no-fix", "mypy", "(in api)"):
            self.assertIn(expected, out)

    def test_unittest_really_runs(self):
        make(self.root, {"test_a.py": "import unittest\nclass A(unittest.TestCase):\n    def test_a(self): pass\n"})
        result = run(self.root, "--run", "tests")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("Ran 1 test", result.stdout)

    def test_go_and_rust(self):
        out = self.checks({"go.mod": "module x\n", "core/Cargo.toml": "[package]\n"})
        self.assertIn("go test ./...", out)
        self.assertIn("cargo test", out)


if __name__ == "__main__":
    unittest.main()
