"""Trajectory data schema: each Episode consists of a sequence of PlannerTurn records."""

from typing import Any, Literal

from pydantic import BaseModel, Field

ExecStatus = Literal["claimed_done", "gave_up", "step_limit", "timeout", "error"]
FailureCategory = Literal["env", "exec", "plan", "unattributed"]


class PrimitiveStep(BaseModel):
    """A single primitive action executed inside an executor."""

    action: str
    # DOM-based executors record a control ID or selector; vision executors record coordinates
    target: str | None = None
    x: float | None = None
    y: float | None = None
    text: str | None = None
    latency_s: float = 0.0
    ok: bool = True
    error: str | None = None


class Cost(BaseModel):
    """API spend and GPU time tracked separately."""

    api_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    gpu_s: float = 0.0


class ExecutorCall(BaseModel):
    executor: str
    subgoal: str
    status: ExecStatus
    # Executor's own self-reported conclusion; do not trust blindly
    message: str = ""
    # Non-empty to distinguish execution errors from infrastructure failures
    error_code: str | None = None
    latency_s: float = 0.0
    est_latency_s: float = 0.0
    cost: Cost = Field(default_factory=Cost)
    steps: list[PrimitiveStep] = Field(default_factory=list)


class VerifierOutput(BaseModel):
    p_done: float
    milestone_probs: dict[str, float] = Field(default_factory=dict)


class PlannerTurn(BaseModel):
    # SHA-256 of the screenshot; the image file itself lives in the screenshot object store
    observation_ref: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # Planner API cost for this turn (teacher mode); 0 for a self-hosted Planner
    cost_usd: float = 0.0
    # Parsed action; None if parsing failed, with raw output kept in raw_action
    action: dict[str, Any] | None = None
    raw_action: str | None = None
    exec_call: ExecutorCall | None = None
    verifier: VerifierOutput | None = None
    # Text portion of the Planner's user message for this turn (task, feedback, observation);
    # combined with the screenshot, this reconstructs the full input for SFT
    prompt_text: str = ""
    # Page features observed at decision time (has_iframe, has_canvas, shadow_root_count, interactive_count)
    features: dict[str, Any] = Field(default_factory=dict)
    # Milestone completion before decision and after executor return, for aligning subgoals to milestones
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
    # Per-component reward breakdown, e.g. outcome / process / cost
    reward: dict[str, float] = Field(default_factory=dict)
    failure: Failure | None = None
    turns: list[PlannerTurn] = Field(default_factory=list)
