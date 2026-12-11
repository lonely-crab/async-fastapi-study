.PHONY: lock build test up smoke experiment demo analyze down

lock:
	uv lock

build:
	docker compose build

test:
	docker compose run --build --rm test

up:
	docker compose build dependency sut load analysis
	docker compose up -d --no-build dependency sut

smoke: up
	python3 runner/smoke.py

experiment: up
	python3 runner/run_experiment.py --profile aa
	python3 runner/run_experiment.py --profile full
	docker compose run --rm analysis

demo: up
	python3 runner/smoke.py
	python3 runner/run_experiment.py --profile demo
	docker compose run --rm analysis

analyze:
	docker compose run --build --rm analysis

down:
	docker compose down
