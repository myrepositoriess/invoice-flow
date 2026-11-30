.PHONY: install samples demo eval eval-corpus eval-llm eval-replay test serve clean

install:
	pip install -r requirements.txt

samples:
	python scripts/generate_samples.py

demo:
	python -m invoiceflow demo

eval:
	python -m invoiceflow eval

eval-corpus:
	python -m invoiceflow eval --corpus sample_inv

eval-llm:        # needs ANTHROPIC_API_KEY; records responses to data/llm_cache
	python -m invoiceflow eval --corpus sample_inv --extractor claude --against heuristic

eval-replay:
	python -m invoiceflow eval --corpus sample_inv --extractor replay --against heuristic

test:
	python -m pytest -q

serve:
	python -m invoiceflow serve

clean:
	rm -rf var .pytest_cache
