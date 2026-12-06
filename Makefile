PYTHON ?= python
IMAGE ?= yubi-bond-pricer:0.3.0

.PHONY: install install-dev test bench run run-local ui docker-build docker-build-nocache docker-run

install:
	$(PYTHON) -m pip install --no-cache-dir -r requirements.txt

install-dev:
	$(PYTHON) -m pip install --no-cache-dir -r requirements-dev.txt

test:
	$(PYTHON) -m pytest

bench:
	$(PYTHON) benchmarks/benchmark_pricing.py

docker-build:
	docker build -t $(IMAGE) .

docker-build-nocache:
	docker build --no-cache -t $(IMAGE) .

docker-run: docker-build
	docker run --rm $(IMAGE)

run: docker-build
	docker run --rm $(IMAGE)

run-local:
	$(PYTHON) src/cli.py demo
	$(PYTHON) benchmarks/benchmark_pricing.py

ui:
	PYTHONPATH=src $(PYTHON) -m uvicorn api:app --host 0.0.0.0 --port 8000
