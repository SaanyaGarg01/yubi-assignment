PYTHON ?= python
IMAGE ?= yubi-bond-pricer:0.1.0

.PHONY: install install-dev test bench run ui docker-build docker-run

install:
	$(PYTHON) -m pip install --no-cache-dir -r requirements.txt

install-dev:
	$(PYTHON) -m pip install --no-cache-dir -r requirements-dev.txt

test:
	$(PYTHON) -m pytest

bench:
	$(PYTHON) benchmarks/benchmark_pricing.py

run:
	$(PYTHON) src/cli.py demo
	$(PYTHON) benchmarks/benchmark_pricing.py

ui:
	PYTHONPATH=src $(PYTHON) -m uvicorn api:app --host 0.0.0.0 --port 8000

docker-build:
	docker build -t $(IMAGE) .

docker-run: docker-build
	docker run --rm $(IMAGE)
