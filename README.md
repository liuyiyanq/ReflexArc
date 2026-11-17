# ReflexArc：快慢双系统 Web Agent

> 状态：构想阶段，尚未开始实现。本文记录项目定位、目标、技术栈和能力覆盖，不含详细架构设计和实施计划。

## 项目简介

一个快慢分工的 Web Agent：一个慢规划器负责理解任务、拆分子目标，并决定每一步交给哪个执行器；多个快执行器负责具体的页面操作。规划器的调度策略不靠手写规则，而是在可验证的 Web 环境里用强化学习训练出来。

项目要回答的问题：在不牺牲成功率的前提下，能否让 Agent 把尽量多的步骤交给又快又便宜的执行器，只在必要时才动用慢而贵的视觉能力。

## 项目目标

以下面的简历条目作为项目的完成标准。X 都是待实测的指标，做完后按实际结果填写，不能预设。

> **ReflexArc｜快慢双系统 Web Agent 与 Agentic RL 训练框架** 2026.XX – 2026.XX
>
> 面向 Web 自动化任务的快慢双系统 Agent。通过统一的 Executor 接口接入 Jev、Browser Use 和视觉 GUI Agent：快执行器处理常规页面操作，视觉 Agent 负责复杂页面兜底，策略模型用 Agentic RL 学习任务拆解和执行器调度；同时配套可验证 Web 环境与评测基准。在同等成功率下，任务耗时降低 X%，调用成本降低 X%。
>
> - **可验证环境与 rollout 调度：** 基于 Go 实现环境服务，抽象 reset / step / verify 环境协议，用 goroutine 支撑 X 路并发 rollout。通过 context 逐级传递单步和整条轨迹的超时取消，取消时按进程组回收浏览器进程树和容器资源；环境池做预热复用和异常实例剔除；数据库用模板克隆实现秒级状态重置，保证奖励可复现。环境就绪耗时从 X s 降到 X s。
> - **Rollout 吞吐优化：** 多轮 rollout 中，模型推理要等浏览器执行，GPU 大量空转。针对这个问题，把环境执行和 vLLM 异步生成解耦并行，同一轨迹的多步共享前缀，开启 Prefix Caching。GPU 利用率从 X% 提升到 X%，单位时间的轨迹产出提升 X 倍。
> - **轨迹数据管线：** 定义统一的轨迹 Schema（观测、动作、执行器、耗时、成本、判定结果），实现采集、去重、脱敏，按规划错误 / 执行错误 / 环境异常做失败归因，并管理数据集版本。累计产出 X 万条轨迹，支撑 Verifier 训练和 RL 迭代。
> - **Verifier 小模型：** 执行器自己报告的“已完成”不可靠。为此基于 PyTorch 训练任务完成判定模型，用于子目标验证和失败重试判定，处理正负样本不均衡和置信度校准，同时作为 RL 的奖励模型。判定准确率 X%，误判完成率从 X% 降到 X%。
> - **Agentic RL 调度策略：** 基于 verl 用 GRPO 训练 X B 策略模型，奖励综合任务成功、耗时和调用成本，学习何时交给快执行器、何时切换视觉兜底，以及失败后如何重试。和固定置信度阈值路由相比，任务成功率提升 X%，平均耗时降低 X%；消融实验分别验证了 Verifier 奖励和 RL 调度的贡献。

**说明：**

- 每个指标都要记录测量口径：任务集、运行次数、取中位数还是 P99。
- 最后一条依赖实验结果。如果 RL 调度相比阈值路由提升不明显，这一条改为以 benchmark 和执行器对比为重心。

## 背景

- **GUI Agent：** 开源模型（Qwen3-VL、GUI-Owl-1.5、UI-TARS-2 等）在 OSWorld、AndroidWorld 上进步很快，但换到没见过的软件环境时成功率下降明显，泛化仍是主要问题。
- **Agentic RL：** 2026 年 Agent 方向的主线之一，用多轮强化学习训练 Agent 完成长任务，并且越来越重视训练环境和可验证评测的建设。
- **Jev：** TypeSafe 推出的快速决策模型，和 Browser Use 合作推出了 Jev Ultrafast，现在是 Browser Use 的 `ultrafast` 模式。它只读 DOM / ARIA，把页面控件编号后，每步输出“操作 + 控件编号”，速度快、成本低。它的局限是：只能通过 API 调用，不能微调；不支持 iframe、Canvas、Shadow DOM；判断任务完成后还需要独立验证；中文页面准确率可能偏低。

三者的结合点：Jev 不能训练，所以把它当作快执行器；RL 训练的是调度它的规划器；视觉 GUI Agent 负责处理 Jev 覆盖不到的页面。

## 系统组成（概览）

| 组件 | 角色 |
|---|---|
| 慢规划器（System 2） | 自部署的 VLM，负责任务拆解和执行器选择，是 RL 训练的对象 |
| 快执行器（System 1） | Jev 处理标准 DOM 页面；视觉 GUI Agent 处理复杂页面，兜底 |
| Verifier | 小模型，判断子目标或整个任务是否真正完成 |
| 可验证环境 | 自建的 Web 应用，通过检查真实状态（数据库、DOM）给出任务结果 |

## 与物理 AI 的对应

这套结构和当前物理 AI 的主流架构同构，项目经验可以平移到具身方向。

| 本项目 | 物理 AI |
|---|---|
| 慢规划器 + 快执行器 | Figure Helix 的 System 2 / System 1，Gemini Robotics 的 ER + 执行模型 |
| “操作 + 控件编号”的离散动作空间 | 技能库，或动作 token 化 |
| Verifier | 机器人任务成功检测器 |
| 执行器路由 | 按场景选择技能 policy |
| 可验证 Web 环境 | 仿真环境与批量评测平台 |

## 技术栈

| 类别 | 技术 |
|---|---|
| 语言 | Python（模型、训练、执行器）、Go（环境服务） |
| 模型训练 | PyTorch、verl（Agentic RL） |
| 推理服务 | vLLM（SGLang 备选） |
| 基座模型 | Qwen3-VL、GUI-Owl-1.5 等开源 VLM |
| 浏览器执行 | Browser Use（含 `ultrafast` / Jev 模式）、TypeSafe Jev API、Playwright |
| 环境与基础设施 | Docker、MySQL、Redis |
| 算力 | 按需租用的 NVIDIA GPU；本地 Mac 只用于开发 |

## 技术栈覆盖

| 能力 | 在项目中的位置 |
|---|---|
| PyTorch | 训练 Verifier 和路由小模型；用 RL 训练规划器 |
| vLLM | 部署规划器；作为 verl 的 rollout 引擎 |
| 数据管线 | 轨迹采集、奖励计算、失败归因 |
| 后端工程 | 可验证环境的搭建、状态重置、并行 rollout 调度 |
| Agent 开发 | 多执行器编排、工具调用、任务验证 |

## 已知约束

- Jev 是外部 API，接口和价格可能变化，项目核心不绑定 Jev，需要保留可替换的执行器。
- RL rollout 调用量大，需要关注 API 成本、限流和结果不确定性。
- 只在自建环境中运行，不在第三方真实网站上批量执行。
- 如果用 Jev 的输出作训练数据，需要先确认 TypeSafe 的使用条款。

## 参考

- [Jev Ultrafast（GitHub）](https://github.com/browser-use/jev-ultrafast)
- [GUI-Owl-1.5 论文](https://arxiv.org/pdf/2602.16855)
- [OpenComputer：可验证的 Computer-use 环境](https://benchmarklist.com/benchmarks/opencomputer_verifiable_software_worlds_for_computer_use_agents/)
- [awesome-ai-agent-papers（2026 Agent 论文合集）](https://github.com/VoltAgent/awesome-ai-agent-papers)
