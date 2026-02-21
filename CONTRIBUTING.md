# Contributing

Thanks for contributing. This project is a FastAPI-based crawler/dashboard for DOJ media discovery, with emphasis on reproducibility and operational visibility.

## Development Setup

1. Fork and clone the repository.
2. Create and activate a virtual environment.
3. Install dependencies.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
```

## Run Locally

Start the API and dashboard:

```powershell
DOJScanner --reload
```

Open `http://127.0.0.1:8000`.

## Basic Validation Before PR

Run at least:

```powershell
python -m compileall app main.py
```

If your change affects crawling behavior, run at least one local job and verify:

- Job status transitions are correct (`queued` -> `running` -> terminal state).
- Metrics and warning banner update as expected.
- Output files are written in `outputs/<job_id>/`.

## Coding Guidelines

- Keep changes focused and small.
- Prefer explicit, readable logic over clever shortcuts.
- Add comments only where behavior is non-obvious.
- Preserve existing response models and API contracts unless the PR explicitly changes them.
- For UI changes, keep desktop and mobile layouts usable.

## PR Checklist

- Describe what changed and why.
- List any API/schema/UI changes.
- Include manual verification steps and outcomes.
- Update `README.md` for user-visible behavior changes.
- Avoid committing local runtime artifacts (`outputs/`, caches, virtualenvs).

## Issue Reports

When reporting a bug, include:

- The input payload (redact sensitive cookie values).
- The observed status/warning/error stages.
- A sample `results.json` snippet (redacted).
- Exact reproduction steps.
