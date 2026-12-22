# Contributing to Slider

Thank you for contributing to **Slider**! This guide explains the development setup, code quality checks, and architectural guidelines.

## Development Setup

Python **3.11+** is required.

```bash
# 1. Create and activate a virtual environment
python -m venv .venv
source .venv/bin/activate   # Windows PowerShell: .venv\Scripts\Activate.ps1

# 2. Install editable package with developer tooling (ruff, mypy, pytest, coverage)
pip install -e . --group dev
# Optional: also install optional extras and PyInstaller standalone executable builder:
pip install -e ".[qr,preview,tray]" --group dev --group build
# or with uv:
uv sync --group dev
```

### Dependency Policy

Prefer the Python standard library and avoid unnecessary third-party dependencies so the tool stays lightweight and reliable across Linux, Windows, and macOS. Only introduce a new runtime dependency when there is a clear, well-justified technical need that cannot be solved cleanly with the standard library.

## Quality Checks

Run all checks locally before opening a pull request:

```bash
# Lint & formatting
ruff check src tests scripts main.py
ruff format --check src tests scripts main.py

# Static type checking
mypy src scripts

# Frontend JS lint, asset-parity & unit tests (Node 20+)
node scripts/lint_js.mjs
node --test tests/js/*.test.mjs

# Unit & integration tests (stdlib unittest or pytest)
python -m unittest discover -s tests -v
python -O -m unittest discover -s tests
# or run the full local CI suite via Make:
make ci

# Environment diagnostics
python main.py --doctor

# Build standalone binary locally via PyInstaller (requires `--group build`) and smoke-test
python scripts/build_exe.py --smoke-test

# Generate CycloneDX 1.5 SBOM and audit Python dependencies
python scripts/generate_sbom.py --output sbom-cyclonedx.json
pip-audit --skip-editable --desc on
```

Optional pre-commit hooks:

```bash
pip install pre-commit
pre-commit install
```

## Coding & Security Guidelines

See [AGENTS.md](AGENTS.md) for the full architecture map and invariants:

- **DRY & shallow nesting:** Share input command execution and key tables in `src/slider/backends/base.py`, privilege elevation in `src/slider/_priv.py`, admin auth/policy in `src/slider/admin_policy.py`, and HTTP helpers across `src/slider/server.py`, `admin_routes.py`, and `ws_handler.py`.
- **Non-blocking hot path:** Never run synchronous reverse DNS or heavy desktop IPC on button-press handlers without TTL caching or background workers.
- **Security invariants:** See [SECURITY.md](SECURITY.md) for the full threat model and expectations:
  - Compare URL tokens with `secrets.compare_digest`.
  - Protect Admin Console APIs (`/<token>/admin`, `/api/admin/*`) behind `--admin-mode` (`first` or `password`), `HttpOnly` session cookies, WebSocket `Origin` checks, and `429` login/token brute-force lockouts.
  - Keep `Cache-Control: no-store`, `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, and `Content-Security-Policy` headers intact.
  - Never create `--permanent` firewall rules or invoke Polkit-prompting commands during `--doctor`.
- **Cross-platform tests:** Add unit tests in `tests/` (with mocked OS/subprocess layers where needed) for every new feature or bug fix.

## Git Commit & Pull Request Guidelines

Use **[Conventional Commits](https://www.conventionalcommits.org/)** in all commit messages:

```text
<type>[optional scope]: <imperative lowercase description>
```

Common types:
- `feat:` — new user-facing capability or CLI/UI feature
- `fix:` — bug fix
- `perf:` — performance or memory optimization
- `refactor:` — internal code cleanup without changing behavior
- `docs:` — documentation (`README.md`, `CONTRIBUTING.md`, docstrings)
- `test:` — adding or updating tests
- `ci:` — GitHub Actions or pre-commit workflow updates
- `chore:` — dependency, config, or repository maintenance

Guidelines:
1. Keep the subject line imperative, lowercase after the colon, under **72 characters**, with no trailing period (for example, `feat(ui): add natural/regular scroll toggle`).
2. Keep commits focused on one logical change and run `ruff check`, `ruff format --check`, `mypy src scripts`, `node scripts/lint_js.mjs`, `node --test tests/js/*.test.mjs`, and `unittest` before committing.
3. Never commit secrets, temporary session tokens, or untracked local artifacts.

## Cutting a Release

`pyproject.toml` (`[project].version`) is the single source of truth for `slider.__version__` and CLI output (`--version`, `--doctor`, Admin Console). To publish a synchronized release:

1. Update `[project].version` in `pyproject.toml` and add a matching `## [<version>]` section in `CHANGELOG.md`.
2. Run all quality checks (`make ci` or `ruff`, `mypy`, `lint_js.mjs`, `node --test`, `unittest`, `--doctor`) and commit cleanly (e.g. `chore(release): prepare v1.3.1`).
3. Create an annotated Git tag matching the exact version and push both `main` and the tag:
   ```bash
   git tag -a v1.3.1 -m "Release v1.3.1"
   git push origin main v1.3.1
   ```
   Pushing `v*` triggers `.github/workflows/release.yml`, which verifies `tag == v<pyproject.toml version> == slider.__version__`, runs CI tests, builds the wheel, source tarball, and standalone Linux/Windows PyInstaller executables, validates metadata with `twine check`, smoke-tests the installed wheel and binaries outside the repo, and publishes the GitHub Release with SHA-256 checksums.
