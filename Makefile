PYTHON ?= python3
CONFIG ?= config.yaml
VENV_PYTHON := .venv/bin/python

.PHONY: run install test

run: install
	$(VENV_PYTHON) gigasbom.py --config "$(CONFIG)"

install: .venv/.requirements

.venv/.requirements: requirements.txt $(VENV_PYTHON)
	$(VENV_PYTHON) -m pip install -r requirements.txt
	touch $@

$(VENV_PYTHON):
	$(PYTHON) -m venv .venv

test: install
	$(VENV_PYTHON) -m unittest -v
