# ReflexArc

**A web agent with fast and slow execution paths, plus tools for training and evaluating routing policies with agentic RL**

ReflexArc routes browser tasks between two executors. **Jev** reads the DOM and accessibility tree to handle lookups, form filling, and clicks. The **vision-language executor (VL)** uses screenshots to interact with charts, embedded pages, and other complex widgets. Both share a single browser session, preserving page state across handoffs.

For routine tasks, a rule-based router picks an executor based on page features. For tasks that span multiple pages, a learned **Planner** breaks the task into subgoals and uses each result to decide what to do next.

## From Headcount Lookup to Room Booking

> How many people are in Administration? Book Room C on June 9 at 11:00 for 1 hour with the title "Admin All Hands (N people)".

![Look up headcount in the directory, switch to the meeting room grid to complete the booking, and verify against the database](assets/handoff.gif)

*This Playwright replay follows a successful GRPO Planner trajectory in the English version of Portal. It creates and checks a booking in a local SQLite database without calling any models.*

| Step | Outcome |
|---|---|
| Planner → Jev | Looks up Administration in the directory and finds 2 people. |
| Planner → VL | Hands off "Admin All Hands (2 people)" and the booking time to the vision executor. VL reaches the step limit after performing the UI actions. |
| Planner → Finish | Planner ends the task. envd queries the database, confirms the booking matches all requirements, and marks the task passed. |

The step limit applies to a single executor turn. The environment checks the final state independently.

## Architecture

```mermaid
flowchart LR
    P["Routing Policy<br/>Rules / Planner"] --> J["Jev · DOM"]
    P --> V["VL · Screenshots"]
    J --> B["envd Sandbox Pool<br/>Chromium · Web Apps"]
    V --> B
    B -->|Page Observation| P
    B -. Screenshots .-> C["Visual Verifier"]
    C -. Completion score .-> P
    B --> E["Verify<br/>SQL · Redis · DOM"]
    E -->|Trajectories and rewards| R["Policy Training<br/>SFT · GRPO"]
    R -->|Update Planner| P
    classDef policy fill:#16304a,stroke:#16304a,color:#fff
    classDef runtime fill:#e4f6f1,stroke:#298470,color:#114b40
    class P,R policy
    class B,E runtime
```

- **Execution & Fallback** · [AgentLoop](reflexarc/rollout/loop.py) manages the full trajectory from Reset to Release. The [rule-based router](reflexarc/rollout/policy.py) prefers VL when it detects iframes, Canvas, or Shadow DOM. Standard pages start with Jev and can fall back to VL if unfinished.
- **Sandbox & Concurrency** · The Go [environment service](envd/cmd/envd/main.go) exposes Reset, Observe, Step, Verify, and Release over [gRPC](proto/reflexarc/env/v1/env.proto). Each instance has an isolated app container, MySQL schema, Redis DB, and Chromium browser. The [instance pool](envd/internal/pool/pool.go) supports pre-warming, lease renewal, timeout reclamation, and fault eviction.
- **Completion Verification** · An optional [Verifier](reflexarc/verifier/train.py) uses Qwen3-VL-2B with LoRA and a classification head to estimate subgoal completion probability for threshold-based fallback. [envd](envd/internal/verify) checks SQL, Redis, DOM, and other task assertions to produce the final verdict.
- **Policy Training** · Teacher trajectories are collected with Qwen3-VL-235B-A22B for [SFT cold start](reflexarc/planner/sft.py), followed by GRPO + LoRA training of a Qwen3-VL-4B Planner using verl. The [reward function](reflexarc/rl/reward.py) combines task success, environment milestones, latency, API cost, and format penalties.
- **Concurrent Rollout** · The [asynchronous AgentLoop](reflexarc/rl/verl_agent_loop.py) samples multiple trajectories concurrently under the same policy version, continuing to serve other requests while waiting on browser I/O. The [single-GPU training script](scripts/gpu/rl_train.sh) configures vLLM sleep mode, FSDP2 offload, chunked logprobs, and dynamic batching.

### Two-Tier Sandbox Pool

The [RL configuration](configs/envd.rl.yaml) reserves 40 guaranteed slots across the 5 apps plus 20 shared slots. The pool reserves capacity and launches browsers on demand. The [scheduler](envd/internal/pool/group.go) allocates slots under a single lock, while container and browser startup and teardown run outside the lock.

1. Within the same app, the scheduler reuses the most recently available instance first (LIFO). When none are idle, the scheduler draws from the app's guaranteed quota first, then borrows from shared capacity.
2. When shared capacity is exhausted, the scheduler evicts the least recently used idle instance from among apps above their guaranteed quotas (LRU). Active leases are never preempted.
3. A Redis DB index is released only after the old instance is cleanly destroyed. If teardown fails, the slot is quarantined so two apps never write to the same DB concurrently.

The [development configuration](configs/envd.dev.yaml) omits `pool_capacity`, keeping isolated per-app pools with fixed Redis DB ranges.

## Engineering Results

| Scenario | Result |
|---|---|
| Routine tasks · 85 tasks × 5 runs | Rule-based routing achieves **68.7%** success, outperforming VL-only (53.6%) and Jev-only (38.8%) by 15.1 and 29.9 percentage points, respectively. Compared with VL-only, P50 task latency drops from 58.43 s to 16.29 s (−72%), and mean API cost drops from $0.00251 to $0.00148 (−41%). |
| Cross-page handoff · 37 held-out app tasks × 3 runs | GRPO Planner **49.5%**, SFT 40.0%, rule-based routing 17.1%, Teacher 52.3%. Evaluated at step 30 selected on the validation set, excluding environment errors. |
| Verifier · 404 validation samples | Accuracy rises from 74.8% (trusting executor self-reports) to **85.9%**. After training with upsampled hard negatives, temperature scaling reduces ECE from 0.110 to 0.061. |
| Training sandbox · legacy per-app pools | 60 total instances collected 13,276 trajectories in ~29 hours. Under 16-way concurrent stress testing, pre-warming cuts initial Reset P50 latency from 18.1 s to 2.1 s. |
| Two-tier pool · local integration test | Under macOS + Colima, the shop and portal apps share 3 slots. With 3 cold starts and 1 cross-app eviction per round, mean Acquire latency was 2.7 s in the first round and 3.9 s in the second (excluding page initialization). |
| Single RTX 4090 24 GB · short-run training comparison | Mean GPU utilization increases from 27% to ~**45%**, and valid trajectories increase from 431 to ~530 per hour (+23%). |

Routine and handoff evaluations use different task suites and vision model versions. Routine task statistics count environment errors as failures, and API costs exclude self-hosted GPU expenses. Reported task scores predate English localization. The repository includes [5 web apps and 202 base tasks](apps/). The handoff task suite, trained weights, and run logs are excluded.

## Quick Start

### Verify Routing Logic Locally

Requires Python 3.12 and uv. Run the following commands from the repository root. The tests mock the browser and executors, covering DOM execution, fallback to VL, Verifier thresholds, and concurrent sandbox cleanup. No GPU or API keys are required.

```bash
uv sync --locked
uv run pytest -q tests/test_agent_loop.py
```

### Launch the Browser Sandbox

The commands below target macOS + Colima and require Go 1.26, Docker CLI, and Docker Compose. The development configuration loads all 5 apps.

```bash
uv run playwright install chromium
make dev-up
make shop-image dash-image cms-image helpdesk-image portal-image
make shop-template dash-template cms-template helpdesk-template portal-template
make envd-run
```

Once `envd listening` appears, open another terminal at the repository root and run `make envd-smoke`. The script allocates an environment over gRPC, opens an order, clicks Ship with Playwright, verifies the order status, and releases the instance. Seeing "Smoke test passed" confirms the pipeline works end to end without invoking any models.

You can also run `uv run python scripts/run_golden.py portal.room.book_001` to verify the database state before and after a meeting room booking.

### Run a Live Routed Task

Copy [.env.example](.env.example) to `.env` and enter your TypeSafe, OpenRouter, and Volcengine Ark API keys. The command below calls external models and incurs API charges.

```bash
uv run python scripts/run_bench.py --configs rule --tasks shop.order.ship_by_no_001 --out runs/quickstart
```

Inspect `runs/quickstart/report.md` and `runs/quickstart/rule/episodes.jsonl`. See [models.yaml](configs/models.yaml) for model roles, rate limits, and pricing configuration.

Press Ctrl+C to stop envd when finished. `make dev-down` stops development dependencies and removes this project's Compose volumes.

## Development

- `make check` lints Go and Python, validates task definitions and data splits, and runs unit tests.
- `make proto` regenerates Go and Python bindings from the [gRPC schema](proto/reflexarc/env/v1/env.proto).
- [GPU setup script](scripts/gpu/prepare.sh) installs SFT and Verifier dependencies. For verl, use the separate `rl` environment defined in [pyproject.toml](pyproject.toml) on Linux with an NVIDIA GPU.

## License

[MIT License](LICENSE) © 2026 Liuyiyan QIAO
