.PHONY: install test cov lint format typecheck build check

install:
	python3 -m pip install -e '.[dev]'

test:
	python3 -m pytest -q

cov:
	python3 -m pytest --cov --cov-report=term-missing

lint:
	python3 -m ruff check src tests
	python3 -m ruff format --check src tests

format:
	python3 -m ruff check --fix src tests
	python3 -m ruff format src tests

typecheck:
	python3 -m mypy

build:
	python3 -m build

check: lint typecheck test
