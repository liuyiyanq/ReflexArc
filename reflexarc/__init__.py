"""ReflexArc：快慢双系统 Web Agent。"""

import os

# Playwright 每次启动都会 fork 出 driver 子进程；gRPC 的 fork 处理函数在已有 gRPC 线程时会让子进程崩溃
# （ev_poll_posix Check failed），driver 随之断开。不需要在子进程里继续用 gRPC，直接关掉。
os.environ.setdefault("GRPC_ENABLE_FORK_SUPPORT", "false")
