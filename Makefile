GO_DIR := envd
GO_MODULE := github.com/liuyiyanq/ReflexArc
# Exclude generated code from formatting checks
GO_SRC = $$(find . -name '*.go' -not -path './gen/*')

.PHONY: check fmt lint test lint-go lint-py test-go test-py proto test-apps shop-e2e dev-up dev-down shop-image shop-template dash-image dash-template cms-image cms-template helpdesk-image helpdesk-template portal-image portal-template envd envd-run envd-smoke tasks-check golden

# Local dependencies run on colima; use the docker compose plugin if available, otherwise standalone docker-compose
COMPOSE := $(shell docker compose version >/dev/null 2>&1 && echo "docker compose" || echo docker-compose)
COMPOSE_FILE := deploy/compose.yaml
dev-up dev-down: export DOCKER_HOST = unix://$(HOME)/.colima/default/docker.sock

check: lint test

# Generate Go and Python code with protoc bundled in grpcio-tools; Go plugins are version-pinned via tool directives in envd/go.mod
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

lint: lint-go lint-py tasks-check

lint-go:
	@cd $(GO_DIR) && out="$$(go tool goimports -local $(GO_MODULE) -l $(GO_SRC))"; \
		if [ -n "$$out" ]; then echo "Formatting required (run make fmt):"; echo "$$out"; exit 1; fi
	cd $(GO_DIR) && go vet ./...

lint-py:
	uv run ruff check .
	uv run ruff format --check .

test: test-go test-py test-apps

test-go:
	cd $(GO_DIR) && go test ./...

test-py:
	uv run pytest -q

# Self-hosted apps are independent uv projects; E2E tests require containers and are run separately via make shop-e2e
test-apps:
	cd apps/shop-admin && uv run --locked pytest -q
	cd apps/dashboard && uv run --locked pytest -q
	cd apps/cms && uv run --locked pytest -q
	cd apps/helpdesk && uv run --locked pytest -q
	cd apps/portal && uv run --locked pytest -q

shop-e2e: dev-up
	apps/shop-admin/scripts/e2e.sh

dev-up:
	@colima status >/dev/null 2>&1 || colima start --cpu 4 --memory 8
	$(COMPOSE) -f $(COMPOSE_FILE) up -d --wait

dev-down:
	$(COMPOSE) -f $(COMPOSE_FILE) down -v --remove-orphans

# shop-admin image and template schema; pass build args (e.g., proxy) via SHOP_BUILD_ARGS
shop-image: export DOCKER_HOST = unix://$(HOME)/.colima/default/docker.sock
shop-image:
	docker build -q $(SHOP_BUILD_ARGS) -t reflexarc/shop-admin:dev apps/shop-admin

shop-template:
	cd apps/shop-admin && uv run python -m shop_admin build-template --server mysql+pymysql://root:reflexarc@127.0.0.1:3306 >/dev/null

dash-image: export DOCKER_HOST = unix://$(HOME)/.colima/default/docker.sock
dash-image:
	docker build -q $(SHOP_BUILD_ARGS) -t reflexarc/dashboard:dev apps/dashboard

dash-template:
	cd apps/dashboard && uv run python -m dashboard build-template --server mysql+pymysql://root:reflexarc@127.0.0.1:3306 >/dev/null

cms-image: export DOCKER_HOST = unix://$(HOME)/.colima/default/docker.sock
cms-image:
	docker build -q $(SHOP_BUILD_ARGS) -t reflexarc/cms:dev apps/cms

cms-template:
	cd apps/cms && uv run python -m cms build-template --server mysql+pymysql://root:reflexarc@127.0.0.1:3306 >/dev/null

helpdesk-image: export DOCKER_HOST = unix://$(HOME)/.colima/default/docker.sock
helpdesk-image:
	docker build -q $(SHOP_BUILD_ARGS) -t reflexarc/helpdesk:dev apps/helpdesk

helpdesk-template:
	cd apps/helpdesk && uv run python -m helpdesk build-template --server mysql+pymysql://root:reflexarc@127.0.0.1:3306 >/dev/null

portal-image: export DOCKER_HOST = unix://$(HOME)/.colima/default/docker.sock
portal-image:
	docker build -q $(SHOP_BUILD_ARGS) -t reflexarc/portal:dev apps/portal

portal-template:
	cd apps/portal && uv run python -m portal build-template --server mysql+pymysql://root:reflexarc@127.0.0.1:3306 >/dev/null

envd:
	cd $(GO_DIR) && go build -o ../bin/envd ./cmd/envd

# Start envd locally: start dependencies and build images and template databases for all apps in the dev config first
envd-run: export DOCKER_HOST = unix://$(HOME)/.colima/default/docker.sock
envd-run: envd
	bin/envd -config configs/envd.dev.yaml

# Run a Reset -> Observe -> Step -> Verify -> Release smoke test with the Python stub (envd must be running)
envd-smoke:
	uv run python scripts/envd_smoke.py

# Validate task definitions and split manifest; if local MySQL is running, also dry-run every SQL check against the template DB
tasks-check:
	cd $(GO_DIR) && go run ./cmd/taskcheck $(if $(MYSQL_DSN),-mysql "$(MYSQL_DSN)") ../apps/shop-admin/tasks ../apps/dashboard/tasks ../apps/cms/tasks ../apps/helpdesk/tasks ../apps/portal/tasks
	uv run python scripts/splits.py check >/dev/null

# Run golden solution scripts for all tasks through envd (envd must be running)
golden:
	uv run python scripts/run_golden.py
