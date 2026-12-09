.PHONY: install migrate seed run test lint

install:
	pip install -r requirements.txt

migrate:
	python manage.py makemigrations
	python manage.py migrate

seed:
	python manage.py seed_demo

storm:
	python manage.py simulate_storm

nowcast:
	python manage.py run_nowcast

run:
	python manage.py runserver 0.0.0.0:8000

test:
	pytest

lint:
	ruff check .

all: install migrate seed storm nowcast run
