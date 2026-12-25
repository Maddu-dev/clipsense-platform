.PHONY: install seed dev test e2e build

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -e ".[embeddings,dev]"
	cd frontend && npm install

seed:
	cd backend && .venv/bin/alembic upgrade head && .venv/bin/python -m scripts.seed

dev:
	cd backend && (nohup .venv/bin/uvicorn app.main:app --port 8000 &)
	cd backend && (WORKER_HTTP_PORT=8011 nohup .venv/bin/python -m worker.runner &)
	cd frontend && npm run dev

test:
	cd backend && .venv/bin/pytest -v

e2e:
	cd frontend && npm run build && npx playwright test

build:
	cd frontend && npm run build
