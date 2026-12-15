# ReflexArc

**快慢路由 Web Agent 与 Agentic RL 训练评测系统**

ReflexArc 把浏览器任务交给两类执行器。Jev 读取 DOM 和无障碍树，处理检索、填表和点击。视觉执行器（VL）根据截图操作图表、嵌入页面等复杂控件。两者共用一个浏览器会话，切换时保留页面状态。

常规任务可以直接按页面特征路由。跨页面任务则由 Planner 拆解子目标，结合上一轮的执行结果决定下一步。

## 从查人数到订会议室

> 行政部有几个人？帮我订 6 月 9 日 11:00 的 C 会议室 1 小时，主题写“行政部全员会（N 人）”。

![从通讯录查询人数，切换到会议室网格完成预订，再校验数据库](assets/handoff.gif)

*根据 GRPO Planner 的一次成功记录，用 Playwright 在本地 Portal 回放关键操作。脚本实际写入并查询数据库，回放时不调用模型。*

| 步骤 | 执行结果 |
|---|---|
| Planner → Jev | 从通讯录查到行政部有 2 人。 |
| Planner → VL | 把“行政部全员会（2 人）”和预订时间交给视觉执行器。VL 操作后达到步数上限。 |
| Planner → Finish | Planner 结束任务。envd 查询数据库，确认预订记录符合要求，判定成功。 |

执行器返回的状态只描述本轮执行。最终成功与否由环境独立判定。

## 系统架构

```mermaid
flowchart LR
    P["路由策略<br/>规则 / Planner"] --> J["Jev · DOM"]
    P --> V["VL · 截图"]
    J --> B["envd 沙箱池<br/>Chromium · Web 应用"]
    V --> B
    B -->|页面观测| P
    B -. 截图 .-> C["视觉 Verifier"]
    C -. 完成概率 .-> P
    B --> E["Verify<br/>SQL · Redis · DOM"]
    E -->|轨迹与奖励| R["策略训练<br/>SFT · GRPO"]
    R -->|更新 Planner| P
    classDef policy fill:#16304a,stroke:#16304a,color:#fff
    classDef runtime fill:#e4f6f1,stroke:#298470,color:#114b40
    class P,R policy
    class B,E runtime
```

- **执行与回退** · [AgentLoop](reflexarc/rollout/loop.py) 管理从 Reset 到 Release 的完整轨迹。[规则路由](reflexarc/rollout/policy.py) 遇到 iframe、Canvas 或 Shadow DOM 时优先派 VL。普通页面先派 Jev，未完成时可切换到 VL。
- **沙箱与并发** · Go [环境服务](envd/cmd/envd/main.go) 通过 [gRPC](proto/reflexarc/env/v1/env.proto) 提供 Reset、Observe、Step、Verify 和 Release。每个实例有独立的应用容器、MySQL schema、Redis DB 和 Chromium。[实例池](envd/internal/pool/pool.go) 支持预热、租约续期、超时回收和故障剔除。
- **完成判断** · 可选的 [Verifier](reflexarc/verifier/train.py) 用 Qwen3-VL-2B、LoRA 和分类头估计子目标完成概率，支持按阈值回退。[envd](envd/internal/verify) 则检查 SQL、Redis、DOM 等任务条件，提供最终判定。
- **策略训练** · 用 Qwen3-VL-235B-A22B 采集 Teacher 轨迹，做 [SFT 冷启动](reflexarc/planner/sft.py)，再用 verl 的 GRPO 和 LoRA 训练 Qwen3-VL-4B Planner。[奖励函数](reflexarc/rl/reward.py) 综合任务成功、环境里程碑、耗时、调用成本与格式惩罚。
- **并发采样** · [异步 AgentLoop](reflexarc/rl/verl_agent_loop.py) 在同一策略版本内并发采样多条轨迹，等待浏览器 I/O 时可继续处理其他请求。[单卡训练脚本](scripts/gpu/rl_train.sh) 配置 vLLM 休眠、FSDP2 offload、分块 logprob 和动态 batch。

### 两级沙箱池

[训练配置](configs/envd.rl.yaml) 为 5 个应用合计保留 40 个槽位，另设 20 个共享槽位。保底只预留容量，浏览器按需启动。[调度器](envd/internal/pool/group.go) 在同一把锁下分配槽位，容器和浏览器的启动与销毁放在锁外执行。

1. 同一应用优先复用最近就绪的实例（LIFO）。无空闲实例时，先使用本应用保底，再借用共享容量。
2. 共享容量用尽时，按 LRU 从其他应用超出保底的空闲实例中选一个回收。活跃租约不被抢占。
3. 旧实例销毁成功后才释放 Redis DB 编号。销毁失败时隔离该槽位，避免两个应用同时写入同一个 DB。

[开发配置](configs/envd.dev.yaml) 省略 `pool_capacity`，各应用继续使用独立池和固定的 Redis DB 区间。

## 工程表现

| 场景 | 结果 |
|---|---|
| 常规任务 · 85 个任务各跑 5 次 | 规则路由成功率 **68.7%**，比全程 VL（53.6%）和全程 Jev（38.8%）分别高 15.1 和 29.9 个百分点。相比 VL，任务耗时 P50 从 58.43 s 降到 16.29 s（−72%），平均 API 成本从 0.00251 美元降到 0.00148 美元（−41%）。 |
| 跨页面交接 · 留出应用 37 个任务各跑 3 次 | GRPO Planner **49.5%**，SFT 40.0%，规则路由 17.1%，Teacher 52.3%。取验证集选出的第 30 步，剔除环境异常。 |
| Verifier · 404 条验证样本 | 相比直接采信执行器自报，准确率从 74.8% 提高到 **85.9%**。重点负样本上采样训练后，用温度缩放将 ECE 从 0.110 降到 0.061。 |
| 训练沙箱 · 原独立池 | 总容量 60 个实例，约 29 小时采集 13,276 条轨迹。16 路并发压测中，预热将首批 Reset 耗时 P50 从 18.1 s 降至 2.1 s。 |
| 两级池 · 本地联调 | macOS + Colima 下，订单和门户应用共用 3 个槽位。每轮 3 次冷启动、1 次跨应用回收，两轮平均 Acquire 耗时分别为 2.7 s 和 3.9 s（不含页面初始化）。 |
| 单卡 RTX 4090 24 GB · 短程训练对比 | GPU 平均利用率从 27% 提高到约 **45%**，有效轨迹从每小时 431 条增至约 530 条（+23%）。 |

常规任务与交接任务使用不同的任务集和视觉模型版本。常规任务统计将环境异常计为失败，API 成本不含自部署 GPU 费用。仓库包含 [5 个 Web 应用和 202 个基础任务](apps/)，交接任务集、训练权重和运行日志未随代码发布。

## 快速开始

### 本地检查路由逻辑

使用 Python 3.12 和 uv。在仓库根目录运行以下命令，测试会模拟浏览器和执行器，覆盖 DOM 直达、视觉回退、Verifier 阈值和并发回收，无需 GPU 或 API Key。

```bash
uv sync --locked
uv run pytest -q tests/test_agent_loop.py
```

### 启动浏览器沙箱

以下命令适用于 macOS + Colima，需要 Go 1.26、Docker CLI 和 Docker Compose。开发配置会加载全部 5 个应用。

```bash
uv run playwright install chromium
make dev-up
make shop-image dash-image cms-image helpdesk-image portal-image
make shop-template dash-template cms-template helpdesk-template portal-template
make envd-run
```

看到 `envd listening` 后，在另一个终端进入仓库根目录运行 `make envd-smoke`。脚本通过 gRPC 分配环境，打开订单，使用 Playwright 点击发货，验证订单状态并归还实例。看到“冒烟通过”即表示这条链路正常，全程无需模型调用。

也可以运行 `uv run python scripts/run_golden.py portal.room.book_001`，验证会议室预订前后数据库状态的变化。

### 运行一次真实路由

参照 [.env.example](.env.example) 在本地 `.env` 填入 TypeSafe、OpenRouter 和火山方舟的 API Key。以下命令会调用外部模型并产生费用。

```bash
uv run python scripts/run_bench.py --configs rule --tasks shop.order.ship_by_no_001 --out runs/quickstart
```

查看 `runs/quickstart/report.md` 和 `runs/quickstart/rule/episodes.jsonl`。可在 [models.yaml](configs/models.yaml) 查看模型角色、限流和计费配置。

结束后用 Ctrl+C 停止 envd。`make dev-down` 会停止开发依赖并删除本项目的 Compose 数据卷。

## 开发

- `make check` 检查 Go 和 Python 代码、任务定义、数据划分及单元测试。
- `make proto` 根据 [gRPC 协议](proto/reflexarc/env/v1/env.proto) 重新生成 Go 和 Python 代码。
- [GPU 环境准备](scripts/gpu/prepare.sh) 安装 SFT 和 Verifier 依赖。verl 使用独立的 `rl` 环境，需要 Linux 和 NVIDIA GPU，见 [pyproject.toml](pyproject.toml)。

## 许可证

[MIT License](LICENSE) © 2026 Liuyiyan QIAO
