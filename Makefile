.PHONY: setup test lint types doctor check backtest
setup:
	python -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
test:
	pytest -q
lint:
	ruff check . && ruff format --check .
types:
	mypy sauh
doctor:
	python -m sauh.cli doctor
check: lint types test doctor
backtest:
	python -m sauh.cli backtest --strategy donchian --coin SOL --interval 1h
