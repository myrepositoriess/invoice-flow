.PHONY: install samples demo eval test serve clean

install:
	pip install -r requirements.txt

samples:
	python scripts/generate_samples.py

demo:
	python -m invoiceflow demo

eval:
	python -m invoiceflow eval

test:
	python -m pytest -q

serve:
	python -m invoiceflow serve

clean:
	rm -rf var .pytest_cache
