"""ReflexArc: A fast/slow dual-system web agent."""

import os

# Playwright forks a driver subprocess on every launch; when gRPC threads already exist, gRPC's fork handler
# crashes the child process (ev_poll_posix Check failed) and drops the driver. Child processes do not need gRPC,
# so disable fork support.
os.environ.setdefault("GRPC_ENABLE_FORK_SUPPORT", "false")
