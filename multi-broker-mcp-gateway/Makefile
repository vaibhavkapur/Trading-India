PYTHON ?= python3
UV ?= $(if $(wildcard .venv/bin/uv),.venv/bin/uv,uv)
ENV_PY := .venv/bin/python
RUFF := .venv/bin/ruff

.PHONY: setup lint test integration-test security ci demo report serve
setup:
	@if command -v "$(UV)" >/dev/null 2>&1; then \
		"$(UV)" sync --locked --python 3.12; \
	else \
		$(PYTHON) -m venv .cache/bootstrap && \
		.cache/bootstrap/bin/python -m pip --disable-pip-version-check install uv==0.13.10 && \
		.cache/bootstrap/bin/uv sync --locked --python 3.12; \
	fi

lint:
	$(RUFF) check gateway examples scripts tests
	$(RUFF) format --check gateway examples scripts tests

test:
	$(ENV_PY) -m unittest -v tests.test_contract tests.test_kite

integration-test:
	$(ENV_PY) -m unittest -v tests.test_stdio

security:
	$(ENV_PY) scripts/security.py

ci: lint test integration-test security report

demo:
	$(ENV_PY) -m examples.client

report:
	$(ENV_PY) -m scripts.report

serve:
	@$(ENV_PY) -m gateway.server
