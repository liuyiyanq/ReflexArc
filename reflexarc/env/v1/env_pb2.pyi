import datetime

from google.protobuf import timestamp_pb2 as _timestamp_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class ResetRequest(_message.Message):
    __slots__ = ("task_id", "seed")
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    SEED_FIELD_NUMBER: _ClassVar[int]
    task_id: str
    seed: int
    def __init__(self, task_id: _Optional[str] = ..., seed: _Optional[int] = ...) -> None: ...

class ResetResponse(_message.Message):
    __slots__ = ("env_id", "cdp_url", "lease_expires_at")
    ENV_ID_FIELD_NUMBER: _ClassVar[int]
    CDP_URL_FIELD_NUMBER: _ClassVar[int]
    LEASE_EXPIRES_AT_FIELD_NUMBER: _ClassVar[int]
    env_id: str
    cdp_url: str
    lease_expires_at: _timestamp_pb2.Timestamp
    def __init__(self, env_id: _Optional[str] = ..., cdp_url: _Optional[str] = ..., lease_expires_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ...) -> None: ...

class ObserveRequest(_message.Message):
    __slots__ = ("env_id",)
    ENV_ID_FIELD_NUMBER: _ClassVar[int]
    env_id: str
    def __init__(self, env_id: _Optional[str] = ...) -> None: ...

class Observation(_message.Message):
    __slots__ = ("url", "title", "screenshot", "screenshot_width", "screenshot_height", "screenshot_scale", "ax_tree", "features", "milestones")
    URL_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    SCREENSHOT_FIELD_NUMBER: _ClassVar[int]
    SCREENSHOT_WIDTH_FIELD_NUMBER: _ClassVar[int]
    SCREENSHOT_HEIGHT_FIELD_NUMBER: _ClassVar[int]
    SCREENSHOT_SCALE_FIELD_NUMBER: _ClassVar[int]
    AX_TREE_FIELD_NUMBER: _ClassVar[int]
    FEATURES_FIELD_NUMBER: _ClassVar[int]
    MILESTONES_FIELD_NUMBER: _ClassVar[int]
    url: str
    title: str
    screenshot: bytes
    screenshot_width: int
    screenshot_height: int
    screenshot_scale: float
    ax_tree: str
    features: PageFeatures
    milestones: _containers.RepeatedCompositeFieldContainer[MilestoneResult]
    def __init__(self, url: _Optional[str] = ..., title: _Optional[str] = ..., screenshot: _Optional[bytes] = ..., screenshot_width: _Optional[int] = ..., screenshot_height: _Optional[int] = ..., screenshot_scale: _Optional[float] = ..., ax_tree: _Optional[str] = ..., features: _Optional[_Union[PageFeatures, _Mapping]] = ..., milestones: _Optional[_Iterable[_Union[MilestoneResult, _Mapping]]] = ...) -> None: ...

class PageFeatures(_message.Message):
    __slots__ = ("has_iframe", "has_canvas", "shadow_root_count", "interactive_count")
    HAS_IFRAME_FIELD_NUMBER: _ClassVar[int]
    HAS_CANVAS_FIELD_NUMBER: _ClassVar[int]
    SHADOW_ROOT_COUNT_FIELD_NUMBER: _ClassVar[int]
    INTERACTIVE_COUNT_FIELD_NUMBER: _ClassVar[int]
    has_iframe: bool
    has_canvas: bool
    shadow_root_count: int
    interactive_count: int
    def __init__(self, has_iframe: _Optional[bool] = ..., has_canvas: _Optional[bool] = ..., shadow_root_count: _Optional[int] = ..., interactive_count: _Optional[int] = ...) -> None: ...

class MilestoneResult(_message.Message):
    __slots__ = ("id", "reached")
    ID_FIELD_NUMBER: _ClassVar[int]
    REACHED_FIELD_NUMBER: _ClassVar[int]
    id: str
    reached: bool
    def __init__(self, id: _Optional[str] = ..., reached: _Optional[bool] = ...) -> None: ...

class StepRequest(_message.Message):
    __slots__ = ("env_id", "action")
    ENV_ID_FIELD_NUMBER: _ClassVar[int]
    ACTION_FIELD_NUMBER: _ClassVar[int]
    env_id: str
    action: Action
    def __init__(self, env_id: _Optional[str] = ..., action: _Optional[_Union[Action, _Mapping]] = ...) -> None: ...

class Action(_message.Message):
    __slots__ = ("click", "type", "key", "scroll", "goto", "wait")
    CLICK_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    KEY_FIELD_NUMBER: _ClassVar[int]
    SCROLL_FIELD_NUMBER: _ClassVar[int]
    GOTO_FIELD_NUMBER: _ClassVar[int]
    WAIT_FIELD_NUMBER: _ClassVar[int]
    click: Click
    type: Type
    key: Key
    scroll: Scroll
    goto: Goto
    wait: Wait
    def __init__(self, click: _Optional[_Union[Click, _Mapping]] = ..., type: _Optional[_Union[Type, _Mapping]] = ..., key: _Optional[_Union[Key, _Mapping]] = ..., scroll: _Optional[_Union[Scroll, _Mapping]] = ..., goto: _Optional[_Union[Goto, _Mapping]] = ..., wait: _Optional[_Union[Wait, _Mapping]] = ...) -> None: ...

class Click(_message.Message):
    __slots__ = ("x", "y")
    X_FIELD_NUMBER: _ClassVar[int]
    Y_FIELD_NUMBER: _ClassVar[int]
    x: float
    y: float
    def __init__(self, x: _Optional[float] = ..., y: _Optional[float] = ...) -> None: ...

class Type(_message.Message):
    __slots__ = ("text",)
    TEXT_FIELD_NUMBER: _ClassVar[int]
    text: str
    def __init__(self, text: _Optional[str] = ...) -> None: ...

class Key(_message.Message):
    __slots__ = ("key",)
    KEY_FIELD_NUMBER: _ClassVar[int]
    key: str
    def __init__(self, key: _Optional[str] = ...) -> None: ...

class Scroll(_message.Message):
    __slots__ = ("x", "y", "delta_x", "delta_y")
    X_FIELD_NUMBER: _ClassVar[int]
    Y_FIELD_NUMBER: _ClassVar[int]
    DELTA_X_FIELD_NUMBER: _ClassVar[int]
    DELTA_Y_FIELD_NUMBER: _ClassVar[int]
    x: float
    y: float
    delta_x: float
    delta_y: float
    def __init__(self, x: _Optional[float] = ..., y: _Optional[float] = ..., delta_x: _Optional[float] = ..., delta_y: _Optional[float] = ...) -> None: ...

class Goto(_message.Message):
    __slots__ = ("url",)
    URL_FIELD_NUMBER: _ClassVar[int]
    url: str
    def __init__(self, url: _Optional[str] = ...) -> None: ...

class Wait(_message.Message):
    __slots__ = ("ms",)
    MS_FIELD_NUMBER: _ClassVar[int]
    ms: int
    def __init__(self, ms: _Optional[int] = ...) -> None: ...

class StepResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class VerifyRequest(_message.Message):
    __slots__ = ("env_id", "answer")
    ENV_ID_FIELD_NUMBER: _ClassVar[int]
    ANSWER_FIELD_NUMBER: _ClassVar[int]
    env_id: str
    answer: str
    def __init__(self, env_id: _Optional[str] = ..., answer: _Optional[str] = ...) -> None: ...

class VerifyResponse(_message.Message):
    __slots__ = ("success", "checks")
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    CHECKS_FIELD_NUMBER: _ClassVar[int]
    success: bool
    checks: _containers.RepeatedCompositeFieldContainer[CheckResult]
    def __init__(self, success: _Optional[bool] = ..., checks: _Optional[_Iterable[_Union[CheckResult, _Mapping]]] = ...) -> None: ...

class CheckResult(_message.Message):
    __slots__ = ("index", "type", "passed", "detail")
    INDEX_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    PASSED_FIELD_NUMBER: _ClassVar[int]
    DETAIL_FIELD_NUMBER: _ClassVar[int]
    index: int
    type: str
    passed: bool
    detail: str
    def __init__(self, index: _Optional[int] = ..., type: _Optional[str] = ..., passed: _Optional[bool] = ..., detail: _Optional[str] = ...) -> None: ...

class HeartbeatRequest(_message.Message):
    __slots__ = ("env_id",)
    ENV_ID_FIELD_NUMBER: _ClassVar[int]
    env_id: str
    def __init__(self, env_id: _Optional[str] = ...) -> None: ...

class HeartbeatResponse(_message.Message):
    __slots__ = ("lease_expires_at",)
    LEASE_EXPIRES_AT_FIELD_NUMBER: _ClassVar[int]
    lease_expires_at: _timestamp_pb2.Timestamp
    def __init__(self, lease_expires_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ...) -> None: ...

class ReleaseRequest(_message.Message):
    __slots__ = ("env_id",)
    ENV_ID_FIELD_NUMBER: _ClassVar[int]
    env_id: str
    def __init__(self, env_id: _Optional[str] = ...) -> None: ...

class ReleaseResponse(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...
