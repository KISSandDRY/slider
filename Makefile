.PHONY: lint fmt typecheck test test-opt cov js doctor build-dry ci

PYTHON ?= .venv/bin/python
RUFF ?= .venv/bin/ruff

lint:
	$(RUFF) check src tests scripts main.py
	$(RUFF) format --check src tests scripts main.py

fmt:
	$(RUFF) check --fix src tests scripts main.py
	$(RUFF) format src tests scripts main.py

typecheck:
	$(PYTHON) -m mypy src scripts

js:
	@for f in src/slider/web/*.js; do node --check "$$f" || exit 1; done

test:
	$(PYTHON) -m unittest discover -s tests -v

test-opt:
	$(PYTHON) -O -m unittest discover -s tests

cov:
	$(PYTHON) -m coverage run -m unittest discover -s tests -v
	$(PYTHON) -m coverage report --skip-covered --fail-under=75

doctor:
	$(PYTHON) main.py --doctor

build-dry:
	$(PYTHON) scripts/build_exe.py --dry-run --include-version

ci: lint typecheck js cov test-opt doctor build-dry
