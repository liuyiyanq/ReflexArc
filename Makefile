GO_DIR := envd
GO_MODULE := github.com/liuyiyanq/ReflexArc
# 生成代码不参与格式检查
GO_SRC = $$(find . -name '*.go' -not -path './gen/*')

.PHONY: check fmt lint test lint-go lint-py test-go test-py proto

check: lint test

# 用 grpcio-tools 自带的 protoc 生成 Go 和 Python 代码；Go 插件由 envd/go.mod 的 tool 指令固定版本
proto:
	rm -f envd/gen/envv1/*.pb.go reflexarc/env/v1/env_pb2*.py reflexarc/env/v1/env_pb2*.pyi
	mkdir -p envd/gen/envv1
	uv run python -m grpc_tools.protoc -I proto \
		--plugin=protoc-gen-go="$$(cd $(GO_DIR) && go tool -n protoc-gen-go)" \
		--plugin=protoc-gen-go-grpc="$$(cd $(GO_DIR) && go tool -n protoc-gen-go-grpc)" \
		--go_out=$(GO_DIR) --go_opt=module=$(GO_MODULE)/envd \
		--go-grpc_out=$(GO_DIR) --go-grpc_opt=module=$(GO_MODULE)/envd \
		--python_out=. --pyi_out=. --grpc_python_out=. \
		proto/reflexarc/env/v1/env.proto

fmt:
	cd $(GO_DIR) && go tool goimports -local $(GO_MODULE) -w $(GO_SRC)
	uv run ruff check --fix .
	uv run ruff format .

lint: lint-go lint-py

lint-go:
	@cd $(GO_DIR) && out="$$(go tool goimports -local $(GO_MODULE) -l $(GO_SRC))"; \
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
