# The one list of every test, build and run command in this repo (issue 87). CI calls only these targets,
# apart from setting up Python. `make help` lists them.
#
# Variables, with their defaults:
#   PYTHON=python3       the interpreter
#   SHARD=               one mutation shard, I/N counting from 0, e.g. 0/8 (empty: every bug)
#   JOBS=4               mutation workers
#   OUT=                 file for the mutation survivors (empty: none)
#   MUTATE_ARGS=         more arguments for scripts/mutate.py
#   MATRIX_ARGS=         arguments for scripts/test_matrix.py, e.g. "--files algorithm.py --out matrix.json"
#   MATRIX=              a matrix file for test-headers-matrix
#   BENCH_ARGS=          arguments for bench/run_bench.py, e.g. --quick
#   PYTEST=pytest        the pytest command (CI runs plain pytest, not python -m pytest)

PYTHON ?= python3
SHARD ?=
JOBS ?= 4
OUT ?=
MUTATE_ARGS ?=
MATRIX_ARGS ?=
MATRIX ?= matrix.json
BENCH_ARGS ?=
PYTEST ?= pytest
W3C_ARGS ?=

MUTATE = $(PYTHON) scripts/mutate.py $(if $(SHARD),--shard $(SHARD)) -j $(JOBS) $(if $(OUT),--out $(OUT)) $(MUTATE_ARGS)

.PHONY: help ci install-dev test-headers test test-nodeps w3c w3c-report bench mutate mutate-report \
	test-matrix test-headers-matrix examples

help: ## List every target
	@grep -E '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | sed 's/:.*## /\t/' | expand -t 22

ci: test-headers test w3c ## What the CI job runs after installing, in its order

install-dev: ## Install the package editable, with the dev and postgres extras
	$(PYTHON) -m pip install -e ".[dev,postgres]"

test-headers: ## Check every test's header (TESTING.md)
	$(PYTHON) scripts/check_test_headers.py

test: ## pytest (REQUIRE_POSTGRES=1 or REQUIRE_NODE=1 fail instead of skipping)
	$(PYTEST)

test-nodeps: ## The zero-dependency runner (RULES.md E1)
	$(PYTHON) run_tests.py

w3c: ## W3C conformance, failing below the floor of 154 (RULES.md E2)
	$(PYTHON) tests/w3c/runner.py --min 154

w3c-report: ## The full W3C conformance report (add -v detail with W3C_ARGS=-v)
	$(PYTHON) tests/w3c/runner.py $(W3C_ARGS)

bench: ## Throughput benchmark (bench/README.md)
	$(PYTHON) bench/run_bench.py $(BENCH_ARGS)

mutate: ## Mutation testing (exit 3: survivors not in scripts/mutation-baseline.txt)
	$(MUTATE)

mutate-report: ## The same, but survivors not in the baseline still pass (exit 3), as the mutation workflow reports them
	$(MUTATE) || [ $$? = 3 ]

test-matrix: ## Which planted bugs each test catches (scripts/test_matrix.py, TESTING.md)
	$(PYTHON) scripts/test_matrix.py $(MATRIX_ARGS)

test-headers-matrix: ## Check each header's Catches against MATRIX
	$(PYTHON) scripts/check_test_headers.py --matrix $(MATRIX)

examples: ## Run every example in examples/
	@set -e; for f in examples/[0-9]*.py; do echo "== $$f"; $(PYTHON) $$f; done
