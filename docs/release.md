# Release checklist

This repository does not publish releases or PyPI packages automatically.

## Before a release

1. Run `python -m unittest -v` and `python -m pytest --cov=macro_recorder --cov=macroni --cov=server -v`.
2. Run `python -m ruff check .`, `python -m ruff format --check .`, and `python -m mypy`.
3. Run `python -m bandit -r macro_recorder macroni server.py -ll`.
4. Run `python -m pip_audit`; investigate any reported dependency.
5. Update `pyproject.toml` and `CHANGELOG.md` using semantic versioning.
6. Run `python -m build` and `python -m twine check dist/*`.
7. Install the wheel into a clean virtual environment and verify imports and all
   console entry points.
8. Confirm the workflow database migrates cleanly: open an existing `workflows.sqlite3`
   from the previous release with the new version (schema changes need a new
   `SCHEMA_VERSION` migration step in `macro_recorder/workflows/store.py`).
9. Inspect the GitHub Actions matrix. Do not represent an unrun platform as validated.

## Tag validation

The release workflow requires a tag such as `v0.2.0` to match
`project.version` in `pyproject.toml`. Creating a tag or GitHub release requires
explicit authorization.

The workflow builds artifacts but does not publish them to PyPI or create a
GitHub release. Preserve generated artifacts for independent review.
