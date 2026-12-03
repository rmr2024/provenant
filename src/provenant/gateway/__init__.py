"""MCP gateway: sits between an agent and one upstream MCP server."""

from provenant.gateway.audit import AuditLog
from provenant.gateway.relay import C2S, S2C, Interceptor, Relay, run_stdio_gateway

__all__ = ["C2S", "S2C", "AuditLog", "Interceptor", "Relay", "run_stdio_gateway"]
