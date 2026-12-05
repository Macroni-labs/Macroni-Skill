# Contributing

Thanks for helping improve Macroni. The project is early-stage; please keep changes
focused, preserve the existing MCP tool contract where practical, and describe
platform limitations rather than claiming untested support.

## Development setup

Use Python 3.10 or later:

```bash
git clone https://github.com/Macroni-labs/Macroni-Skill.git
cd Macroni-Skill
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

On Windows, activate with
`.venv\Scripts\Activate.ps1`. The project currently supports macOS and Windows only.

## Validate changes

Run the automated tests:

```bash
python -m unittest -v
```

The test suite must remain independent of a real desktop. Mock screen capture and
input APIs for tests that exercise desktop operations. Do not submit messages, delete
files, make purchases, or perform other consequential actions as part of automated
testing.

For code changes, also run `python -m py_compile` on modified Python modules and
`git diff --check`. Update directly related documentation and add focused tests for
new behavior.

Before submitting, the project quality baseline is:

```bash
python -m ruff check .
python -m ruff format --check .
python -m mypy
python -m pytest --cov=macro_recorder --cov=macroni --cov=server -v
python -m bandit -r macro_recorder macroni server.py -ll
python -m pip_audit
python -m build
python -m twine check dist/*
```

## Change guidelines

- Keep OS-specific code behind the existing platform backend boundary.
- Use type hints and validate untrusted tool inputs.
- Preserve existing MCP tool names and response shapes unless the change explicitly
  requires a versioned compatibility change.
- Do not add placeholder modules, speculative integrations, or dependencies without a
  concrete implementation need.
- Do not include credentials, screenshots, local configuration, or generated build
  artifacts in commits.
- Document platform and permission requirements honestly.

## Pull requests

Explain the user-visible behavior, affected platforms, security impact, and tests run.
If a change needs permissions or desktop access, state that clearly and provide a safe
manual verification procedure. Never include sensitive screen contents or secrets in
issues or pull requests.

Conventional Commit subjects are used in recent repository history; concise subjects
such as `feat(mcp): add window listing` or `docs: explain permissions` are preferred.
