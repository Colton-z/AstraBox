"""The deployment's MCP endpoint: A2A's task operations, for the caller as themselves.

A person's MCP client (Claude Desktop, Cursor, a script) works with their Agent
conversations through the same tools an Assistant uses in its box, run on the
same A2A service: every conversation is a context and every message a task,
whether it was sent from the console, the CLI, A2A or here.
"""

from __future__ import annotations

from typing import Any

from astrabox.common.utils.errors import APIError
from astrabox.common.utils.user_context import UserContext
from astrabox.core.service.orchestrator.agent.assistant_agent_tools import call_task_tool, task_tools
from astrabox.core.service.orchestrator.mcp_client_token_service import require_scope_for_tool


class AgentMCPService:
    """The tool catalogue and dispatch behind ``/api/v1/mcp``."""

    async def handle_tools_list(self) -> dict[str, Any]:
        return {"tools": task_tools()}

    async def handle_tool_call(
        self,
        user: UserContext,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        scope: str | None = None,
    ) -> dict[str, Any]:
        """Run one tool for this caller.

        The scope gate is here rather than on the transport because this is the
        one place every tool passes through. A check on the route would cover
        the methods it knows about, and a tool reached another way would not
        meet it.
        """
        require_scope_for_tool(scope, tool_name)
        if tool_name not in {tool["name"] for tool in task_tools()}:
            raise APIError(code="UNKNOWN_TOOL", message=f"unknown tool: {tool_name}", status_code=400)
        return await call_task_tool(name=tool_name, args=arguments, user=user)
