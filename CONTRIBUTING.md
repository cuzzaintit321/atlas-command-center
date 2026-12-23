# Contributing to ATLAS Command Center

Thank you for contributing! Please follow these guidelines to keep the codebase clean, secure, and reliable.

## Local Development Setup

```bash
git clone https://github.com/cuzzaintit321/atlas-command-center.git
cd atlas-command-center
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt -r requirements-dev.txt
```

Start the development server locally on loopback:

```bash
ATLAS_ENV=development uvicorn app.main:app --host 127.0.0.1 --port 8181 --reload
```

## Code Quality & Verification

Before opening a pull request, run the full verification suite:

```bash
ruff check .
bandit -r app
pip-audit -r requirements.txt
node --check app/static/app.js
pytest -v
docker compose config --quiet
```

If Docker is available locally, you can also verify the container build:

```bash
docker compose build
```

## Engineering Standards

- **SQL Safety**: Keep all SQL queries as static literal strings with parameterized `?` bindings. Do not interpolate table or column names into SQL strings.
- **Frontend Safety**: Build UI elements via DOM APIs (`el(...)` / `document.createTextNode`) in `app/static/app.js`. Do not introduce `innerHTML` or inline `onclick` handlers that violate the strict `Content-Security-Policy`.
- **Validation & Tests**: Add or update unit, integration, and security regression tests in `tests/test_app.py` for every bug fix or new feature.
- **Secrets**: Never commit `.env`, API keys, tokens, or local SQLite database files (`data/*.db`).
- **Documentation**: Update `README.md`, `docs/ARCHITECTURE.md`, and `CHANGELOG.md` whenever behavior, environment variables, or endpoints change.

## Pull Request Process

1. Create a feature or fix branch from `main`.
2. Keep changes focused and well-tested.
3. Ensure all CI checks in `.github/workflows/tests.yml` pass.
4. Provide a clear summary of changes and observed test results in the PR description.
