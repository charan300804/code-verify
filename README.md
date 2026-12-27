<div align="center">

# ✅ code-verify

### Never claim something works without evidence.

A skill that makes your AI coding agent **prove** its work before it says "done".

![Agent skill](https://img.shields.io/badge/agent-skill-7c3aed?style=for-the-badge)
![Python 3.10+](https://img.shields.io/badge/python-3.10+-3776ab?style=for-the-badge&logo=python&logoColor=white)
![No dependencies](https://img.shields.io/badge/dependencies-none-16a34a?style=for-the-badge)
![License MIT](https://img.shields.io/badge/license-MIT-0891b2?style=for-the-badge)

[Get started](#-get-started-in-3-steps) · [How it works](#-how-it-works) · [The verdicts](#-the-three-verdicts) · [Safety](#-is-it-safe) · [Questions](#-questions)

</div>

---

## 👋 What is this?

AI agents write code fast, and often say "Done, it works!" without checking.
Sometimes it does not work: a bug is hiding, a test was deleted, or half the job is missing.

A **skill** is a set of instructions an AI agent reads before doing a job. This one tells the agent to check its work like a careful reviewer, and to show you the proof.

### See the difference

You ask: *"Lock the account after 5 wrong passwords."*

**Without code-verify**

> Done! The account now locks after 5 wrong passwords. All tests pass. ✨

**With code-verify, on the very same code**

> **Verdict: NOT VERIFIED.** The account never locks.
>
> | What you asked for | Result | Proof |
> |---|---|---|
> | Right password still works | ✅ met | the test passes |
> | Locks after 5 wrong tries | ❌ not met | after 10 wrong tries, the right password still logged in |
>
> **Also found**
> - `login.py:6` the locking part is only a TODO note
> - the test for wrong passwords was deleted
>
> Do you want me to fix these?

"All tests pass" was true. The feature still did not work.

## 🚀 Get started in 3 steps

You need [Git](https://git-scm.com/downloads), [Python](https://www.python.org/downloads/) 3.10 or newer, and [Claude Code](https://claude.com/claude-code).

**1. Copy one command into your terminal**

Windows (PowerShell):

```powershell
git clone https://github.com/charan300804/code-verify.git "$HOME\.claude\skills\code-verify"
```

macOS or Linux:

```bash
git clone https://github.com/charan300804/code-verify.git ~/.claude/skills/code-verify
```

**2. Start a new Claude Code session** inside your project.

**3. Ask in your own words**

> Verify my changes.

You can also type `/code-verify`.

## 🔄 How it works

```mermaid
flowchart LR
    A[Your goal] --> B[Look at the change]
    B --> C[Review it]
    C --> D[Run the checks]
    D --> E[Verdict with proof]
    E --> F[You decide]
```

| Step | In plain words |
|---|---|
| **Your goal** | Writes down what "done" means, so there is something to check against |
| **Look at the change** | Lists every file that changed and anything suspicious in it |
| **Review it** | Reads the code and hunts for bugs and missed cases |
| **Run the checks** | Runs your project's own tests and other checks, and records what really happened |
| **Verdict with proof** | Tells you the result, with proof for every claim |
| **You decide** | Offers to fix the problems, and waits for your yes |

## 🚦 The three verdicts

| Verdict | What it means | What to do |
|---|---|---|
| ✅ **VERIFIED** | Everything you asked for was checked, and it works | Go ahead |
| ❌ **NOT VERIFIED** | Something is broken or missing | Read the list, then let it fix them |
| 🟡 **PARTLY VERIFIED** | Nothing broke, but something could not be checked | Read what was not checked, and decide if it matters |

## 🔍 What it checks

| It looks for | For example |
|---|---|
| **Bugs** | The code crashes when a list is empty |
| **Unfinished work** | A "TODO" left where the feature should be |
| **Weakened tests** | A failing test was deleted or skipped instead of fixed |
| **Missing tests** | New code that no test covers |
| **Broken connections** | A function was renamed, but another file still uses the old name |
| **API problems** | A web address that other apps rely on was removed |
| **Database risks** | A change that would delete data, or fail on tables that already have rows |
| **Needless changes** | Files that were touched for no reason |
| **Failing checks** | Tests, lint (style and mistake checks), type checks and builds |

It finds the right checks by itself for **JavaScript, TypeScript, Python, Go and Rust**. For other languages, the agent can run any command you name.

## 🔒 Is it safe?

- **It does not change your code** while checking. It reports first and asks before fixing.
- **It does not install, publish or deploy anything** by itself.
- **It never opens `.env` files**, where passwords and keys are usually kept.
- **It skips risky commands.** If a "check" would also edit files or reset a database, it is listed but not run.

> [!IMPORTANT]
> Running tests means running the project's own code. Only do that with projects you trust.

## 🤔 What it cannot do

- It cannot promise there are no bugs. It shows what was checked, and what was not.
- It is a set of instructions, not a lock. An agent could still ignore it.
- Some checks need tools you have not installed. It tells you, and never counts that as a pass.

## ❓ Questions

**Will it change my code?**
Not without asking. Some projects' own checks create files, such as build output. If that happens, it tells you which files.

**Do I need to have tests?**
No. Without tests, the agent is told to try the feature directly and show you the result.

**Does it work without Git?**
Partly. Git is how it sees what changed. Without it, it can still run your checks.

**What if the code changes after checking?**
Every result carries a short code called a *fingerprint*. If your code changes, the fingerprint changes too, and the agent must check again.

**Is there a skill for before the coding starts?**
Yes: [repo-intelligence](https://github.com/charan300804/repo-intelligence) helps the agent understand a project first.

---

## 🛠️ For developers

You can run the script without any agent:

```bash
# Describe the current change. Runs no project code.
python scripts/verify.py path/to/project

# Compare with a branch or commit
python scripts/verify.py path/to/project --base main

# Run every check it found, or only some
python scripts/verify.py path/to/project --run
python scripts/verify.py path/to/project --run tests types

# Run any other command and record the result the same way
python scripts/verify.py path/to/project --cmd "tests=make test"
```

It ends with exit code `0` only if every check passed. A test run where no tests ran does not count as a pass.

<details>
<summary><b>Sample output</b></summary>

```text
## Warning signs in added lines (1)
- login.py:6 unfinished: TODO

## Removed or changed for callers and tests (old line numbers) (2)
- test_login.py:9 removed test 'test_wrong_password'
- test_login.py: 1 fewer assertion
```

```text
# Evidence

Code fingerprint: dfa2cf3ccf27

## tests: PASS
- command: python -m unittest discover -s . -p *test*.py
- exit 0, 1.3s
```

Excerpts from the small login example above.

</details>

**Run the tests**

```bash
python scripts/test_verify.py
```

**Files**

```text
code-verify/
├── SKILL.md               the instructions the agent follows
└── scripts/
    ├── verify.py          finds facts and runs checks
    └── test_verify.py     its tests
```

## 📄 License

[MIT](LICENSE)

<div align="center">

Built by [charan300804](https://github.com/charan300804)

</div>
