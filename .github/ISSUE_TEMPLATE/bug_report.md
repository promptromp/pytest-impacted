---
name: Bug report
about: A test left out that should have run, or anything else the plugin gets wrong
title: ''
labels: ''
assignees: ''

---

**What happened**
What you ran and what went wrong. If a test was left out that should have run (or one ran that need not have),
name the changed file, the test, and how the test depends on the file: an import, a conftest, a fixture, a
`pytest_plugins` entry, a data file.

**To reproduce**
The smallest project and commands that show it, ideally a throwaway git repository:
1. `git init`, then the files and a first commit
2. The change (committed, staged or not)
3. The `pytest --impacted ...` (or `impacted-tests ...`) command

**Expected behavior**
What you expected to run, or to happen, instead.

**Session header**
The lines `pytest --impacted ...` prints first (run it without `-q`), from `platform` to the `pytest-impacted:` line.
They name the Python, pytest and plugin versions, the options in effect and the parser backend.

```
paste here
```

**Environment**
- OS:
- `git --version`:
- Under pytest-xdist (`-n`)?
- Extensions installed (packages providing `pytest_impacted.strategies`):

**Additional context**
Anything else that may matter: the CI system, a monorepo or src layout, symlinks, a `pythonpath` setting.
