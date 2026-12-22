.PHONY: setup check format

setup:
	uv sync

# The single gate every change must pass. CI runs exactly this.
check:
	uv run ruff format --check .
	uv run ruff check .
	uv run mypy
	uv run pytest --cov

format:
	uv run ruff format .
	uv run ruff check --fix .
