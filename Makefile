PYTHON ?= $(shell if [ -x .venv/bin/python ]; then echo .venv/bin/python; else echo python3; fi)
CTX = $(PYTHON) -m ctxfolder

.PHONY: install lint test eval check demo clean

install:
	python3 -m venv .venv
	.venv/bin/python -m pip install -e ".[dev]"

lint:
	$(CTX) --context context lint --strict

test:
	$(PYTHON) -m pytest

eval:
	$(PYTHON) scripts/eval.py

check: lint test eval

demo:
	@set -eu; tmp=$$(mktemp -d); trap 'rm -rf "$$tmp"' EXIT; \
	cp -R context "$$tmp/context"; \
	$(CTX) --context "$$tmp/context" build-prompt "Write a welcome email" --output "$$tmp/prompt.md"; \
	$(CTX) --context "$$tmp/context" draft "Write a welcome email" --save drafts/welcome.md; \
	cp context/product/facts.md "$$tmp/facts.md"; \
	echo '- An unapproved demo claim.' >> "$$tmp/facts.md"; \
	status=0; $(CTX) --context "$$tmp/context" guard --file product/facts.md --proposed "$$tmp/facts.md" || status=$$?; \
	test "$$status" -eq 1; \
	echo 'Demo complete: the guard blocked the protected change as expected.'

clean:
	rm -rf .pytest_cache .coverage
	find ctxfolder tests scripts -type d -name __pycache__ -prune -exec rm -rf {} +
