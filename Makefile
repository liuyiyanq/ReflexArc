GO_DIR := envd
GO_MODULE := github.com/liuyiyanq/ReflexArc

.PHONY: check fmt lint test lint-go lint-py test-go test-py

check: lint test

fmt:
	cd $(GO_DIR) && go tool goimports -local $(GO_MODULE) -w .
	uv run ruff check --fix .
	uv run ruff format .

lint: lint-go lint-py

lint-go:
	@cd $(GO_DIR) && out="$$(go tool goimports -local $(GO_MODULE) -l .)"; \
		if [ -n "$$out" ]; then echo "需要格式化（运行 make fmt）："; echo "$$out"; exit 1; fi
	cd $(GO_DIR) && go vet ./...

lint-py:
	uv run ruff check .
	uv run ruff format --check .

test: test-go test-py

test-go:
	cd $(GO_DIR) && go test ./...

test-py:
	uv run pytest -q
