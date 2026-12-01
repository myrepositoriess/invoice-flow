.PHONY: install samples demo eval eval-demo eval-llm eval-replay test serve clean

install:
	pip install -r requirements.txt

samples:
	python scripts/generate_samples.py

demo:
	python -m invoiceflow demo

eval:            # matrix corpus (sample_inv), heuristic -> reports/eval_report.md
	python -m invoiceflow eval

eval-demo:       # smoke run over the unit-test fixtures (data/demo); not the evaluation of record
	python -m invoiceflow eval --corpus demo

eval-llm:        # needs XAI_API_KEY; records responses to data/llm_cache
	python -m invoiceflow eval --extractor grok --against heuristic

eval-replay:
	python -m invoiceflow eval --extractor replay --against heuristic

test:
	python -m pytest -q

serve:
	python -m invoiceflow serve

clean:
	rm -rf var .pytest_cache
