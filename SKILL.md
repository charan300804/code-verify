---
name: code-verify
description: >-
  Use when about to say that coding work is done, fixed, working or ready to merge, and when asked to
  review, check, test or verify a code change, diff, branch or pull request, or whether AI-written code
  is correct or complete. Covers bugs, regressions, failing tests, lint, type checks, builds, missing
  tests, edge cases, API and database compatibility, and unnecessary changes.
---

# Code Verify

**Never claim something works without evidence.** Evidence is the output of a command run on the code as it is now, or a `file:line` you have read. Memory, confidence and "it should work" are not evidence.

While verifying, change nothing in the project. Report first; fix only after the user says yes.

## Workflow

### 1. Write down what "done" means

List the acceptance criteria from the request, one line each, each something you can observe. Include what must keep working. If the request is vague, write the criteria you are assuming and label them as assumed.

### 2. Get the facts

`scripts/verify.py` sits next to this file and needs only Python and git.

```
python <this skill's folder>/scripts/verify.py <repo> [--base <branch or commit>]
```

It lists changed files, warning signs, removed exports, routes, tests and columns, compatibility risks, coverage gaps, needless changes and the checks available. This step runs no project code. Read its last section: it says what it could not see. If a list was cut ("more not shown"), run it again on a subfolder to see the rest.

Then read the whole diff yourself, and enough code around each change to judge it. The script's findings are leads; confirm each before reporting it.

### 3. Review

| Look for | Ask |
|---|---|
| Logic | Does it do what each criterion says? Conditions, order, off-by-one, wrong variable |
| Edge cases | Empty, missing, zero, very large, repeated, two at once, no permission, network failure |
| Regressions | Search every caller of each changed or removed name. Do they still work? |
| Errors | Is any failure hidden, or reported as success? |
| Security | Untrusted input, access checks, secrets |
| API | Could an existing client break? Paths, fields, types, status codes |
| Database | Does it work on tables that already hold data? Can old and new code run during a deploy? |
| Tests | Would they fail if the feature broke? Were any weakened to pass? |
| Unnecessary | Anything the criteria do not need |

A finding needs a `file:line` and a concrete input or situation that goes wrong. Without one, list it as a question.

### 4. Run the checks

These run the project's own code. If you have reason not to trust the project, ask the user first.

```
python <this skill's folder>/scripts/verify.py <repo> --run
python <this skill's folder>/scripts/verify.py <repo> --run tests types
python <this skill's folder>/scripts/verify.py <repo> --cmd "tests=make test"
```

- Each check may take up to 300 seconds (`--timeout`). Run long ones in the background.
- Checks marked "not run by default" may edit files, use a database or need services. Read the command, then run it with `--cmd` if it is safe, or ask.
- Never install packages, migrate a database, deploy or run an auto-fix to get a check working. Ask.
- `COULD NOT START`, `TIMEOUT` and `NO TESTS RAN` are not passes.

Passing tests prove only what they test. For each criterion no test covers, exercise the behaviour directly: call the function, send the request, open the page. Put any throwaway script outside the project; if it only works inside, use a temporary copy of the project.

### 5. Explain each failure

To learn whether a failure is new, run the same check on the old version in a temporary folder:

```
mkdir <temp>/base
git -C <repo> archive -o <temp>/base.tar <base>
cd <temp>
tar -xf base.tar -C base
python <this skill's folder>/scripts/verify.py <temp>/base --run tests
```

If it cannot run there, for example because dependencies are missing, call its origin **unknown**. Never call a failure "pre-existing" or "unrelated" without this evidence.

### 6. Give the verdict

| Verdict | When |
|---|---|
| **VERIFIED** | Every criterion has evidence, every check that applies passed on the current code, and no serious problem was found |
| **NOT VERIFIED** | A criterion is unmet, a check failed because of this change or for an unknown reason, or a serious problem was found |
| **PARTLY VERIFIED** | Nothing failed because of this change, but something could not be checked. Say what, and what would settle it |

Report in this shape:

```
## Verdict: NOT VERIFIED
One sentence saying why.

## Criteria
| Criterion | Result | Evidence |        met / NOT met / not checked

## Checks
| Check | Result | Exit | Evidence |    include the ones that did not run, and why

## Problems                             worst first
1. file:line: what is wrong, the input that shows it, the suggested fix

## Missing tests and edge cases
## Compatibility                        API and database
## Unnecessary changes
## Not checked                          and why

Code fingerprint: <from the last run>
```

Write "none found" rather than dropping a section. For a small change, one line per section is enough.

### 7. Offer the fixes, then stop

End your turn by asking whether to fix the problems found. After approved fixes, run every check again: old evidence says nothing about new code. The fingerprint changes whenever the code does, and stays the same when tested code is committed.

## Before you say "done"

| Thought | What to do |
|---|---|
| "It's a small change" | Then checking is quick. Check. |
| "The tests passed earlier" | Compare fingerprints. If they differ, run them again. |
| "That failure is unrelated" | Show it on the old version, or say unknown. |
| "There are no tests" | Exercise the behaviour directly and show the output. |
| "It compiles" | That is one check, not a criterion. |
| "I wrote it, so I know it works" | That is a reason to look harder. |
| "The user is in a hurry" | Shorten the report, not the checks. Say what was not checked. |
