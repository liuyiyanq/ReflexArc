"""轨迹数据的 schema：一条轨迹（Episode）由若干规划回合（PlannerTurn）组成。"""

from typing import Any, Literal

from pydantic import BaseModel, Field

ExecStatus = Literal["claimed_done", "gave_up", "step_limit", "timeout", "error"]
FailureCategory = Literal["env", "exec", "plan", "unattributed"]


class PrimitiveStep(BaseModel):
    """执行器内部的一个原子动作。"""

    action: str
    # DOM 类执行器记录控件编号或选择器，视觉执行器记录坐标
    target: str | None = None
    x: float | None = None
    y: float | None = None
    text: str | None = None
    latency_s: float = 0.0
    ok: bool = True
    error: str | None = None


class Cost(BaseModel):
    """API 花费和 GPU 时间分开记。"""

    api_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    gpu_s: float = 0.0


class ExecutorCall(BaseModel):
    executor: str
    subgoal: str
    status: ExecStatus
    # 执行器自己的结论，不可直接信任
    message: str = ""
    # 非空时区分执行失败与基础设施异常
    error_code: str | None = None
    latency_s: float = 0.0
    est_latency_s: float = 0.0
    cost: Cost = Field(default_factory=Cost)
    steps: list[PrimitiveStep] = Field(default_factory=list)


class VerifierOutput(BaseModel):
    p_done: float
    milestone_probs: dict[str, float] = Field(default_factory=dict)


class PlannerTurn(BaseModel):
    # 截图内容的 sha256，图片本身存在对象目录里
    observation_ref: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # Planner 本回合的 API 花费（teacher 模式）；自部署 Planner 为 0
    cost_usd: float = 0.0
    # 解析后的动作；解析失败时为 None，原始文本放在 raw_action
    action: dict[str, Any] | None = None
    raw_action: str | None = None
    exec_call: ExecutorCall | None = None
    verifier: VerifierOutput | None = None
    # Planner 本回合用户消息的文字部分（任务、反馈、观测），与截图一起可以还原完整输入，用于 SFT
    prompt_text: str = ""
    # 决策时观测到的页面特征（has_iframe、has_canvas、shadow_root_count、interactive_count）
    features: dict[str, Any] = Field(default_factory=dict)
    # 决策时和执行器返回后各里程碑是否达成，用于把子目标对齐到里程碑
    milestones_before: dict[str, bool] = Field(default_factory=dict)
    milestones_after: dict[str, bool] = Field(default_factory=dict)


class Failure(BaseModel):
    category: FailureCategory
    reason: str
    turn_index: int | None = None


class Episode(BaseModel):
    episode_id: str
    task_id: str
    seed: int
    split: str
    env_version: str
    code_commit: str
    model_ckpt: str
    success: bool
    verify_details: list[dict[str, Any]] = Field(default_factory=list)
    # 奖励各分项，如 outcome / process / cost
    reward: dict[str, float] = Field(default_factory=dict)
    failure: Failure | None = None
    turns: list[PlannerTurn] = Field(default_factory=list)
