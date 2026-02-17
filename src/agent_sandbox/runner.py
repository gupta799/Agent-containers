"""Agent runner — drives the full Claude agent loop with sandboxed tools.

This is the integration layer between the Anthropic SDK's tool-use loop
and the Sandbox.  It handles:

  1. Building the initial messages list.
  2. Calling the Anthropic API with the sandboxed tool definitions.
  3. Dispatching tool_use blocks to the correct sandboxed tool.
  4. Accumulating the conversation until the model stops (end_turn or
     max_tokens).
  5. Returning the final text response and audit summary.

The tool-swap happens entirely in step 2 & 3: the model receives identical
tool schemas to Claude Code's built-in tools; every invocation is routed
through the sandbox backend instead of the host OS.

Usage::

    async with Sandbox.from_yaml("sandbox.yaml") as sb:
        result = await run_agent(
            sandbox=sb,
            prompt="Run the test suite and summarise failures.",
            model="claude-opus-4-6",
        )
        print(result.final_response)
        print(result.audit_events)
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import anthropic

from agent_sandbox.sandbox import Sandbox
from agent_sandbox.tools.base import SandboxedTool, ToolResult


@dataclass
class AgentRunResult:
    final_response: str
    """Last text message produced by the model."""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    """All tool_use blocks encountered during the run, in order."""
    stop_reason: str = ""
    messages: list[dict[str, Any]] = field(default_factory=list)
    """Full conversation history."""


class ToolDispatcher:
    """Maps tool names to SandboxedTool instances."""

    def __init__(self, tools: list[SandboxedTool]) -> None:
        self._tools: dict[str, SandboxedTool] = {t.name: t for t in tools}

    async def dispatch(self, name: str, tool_input: dict[str, Any]) -> ToolResult:
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(
                f"Unknown tool: '{name}'. Available: {list(self._tools)}",
                is_error=True,
            )
        return await tool.run(tool_input)


async def run_agent(
    sandbox: Sandbox,
    prompt: str,
    *,
    model: str = "claude-opus-4-6",
    system: str = "",
    max_iterations: int = 50,
    client: anthropic.AsyncAnthropic | None = None,
) -> AgentRunResult:
    """
    Run an agent loop inside *sandbox* until the model stops.

    Args:
        sandbox:        A started (entered) Sandbox instance.
        prompt:         The user prompt to pass to the model.
        model:          Anthropic model ID.
        system:         Optional system prompt prepended to every call.
        max_iterations: Hard limit on tool-use iterations (prevents runaway).
        client:         Optional pre-configured Anthropic client.

    Returns:
        AgentRunResult with the final text response and full history.
    """
    client = client or anthropic.AsyncAnthropic()
    tools_list = sandbox.tools()
    dispatcher = ToolDispatcher(tools_list)
    tool_defs = [t.tool_definition() for t in tools_list]

    messages: list[dict[str, Any]] = [
        {"role": "user", "content": prompt}
    ]
    all_tool_calls: list[dict[str, Any]] = []
    final_response = ""
    stop_reason = ""

    for iteration in range(max_iterations):
        kwargs: dict[str, Any] = dict(
            model=model,
            max_tokens=4096,
            tools=tool_defs,
            messages=messages,
        )
        if system:
            kwargs["system"] = system

        response = await client.messages.create(**kwargs)
        stop_reason = response.stop_reason or ""

        # Accumulate assistant turn.
        assistant_content: list[dict[str, Any]] = []
        pending_tool_uses: list[dict[str, Any]] = []

        for block in response.content:
            if block.type == "text":
                final_response = block.text
                assistant_content.append({"type": "text", "text": block.text})
            elif block.type == "tool_use":
                tool_call = {
                    "id": block.id,
                    "name": block.name,
                    "input": block.input,
                }
                all_tool_calls.append(tool_call)
                pending_tool_uses.append(tool_call)
                assistant_content.append({
                    "type": "tool_use",
                    "id": block.id,
                    "name": block.name,
                    "input": block.input,
                })

        messages.append({"role": "assistant", "content": assistant_content})

        # If no tool calls, the model is done.
        if not pending_tool_uses or stop_reason == "end_turn":
            break

        # Dispatch all tool calls (potentially in parallel for independent tools).
        tool_results = await asyncio.gather(
            *[
                dispatcher.dispatch(tc["name"], tc["input"])
                for tc in pending_tool_uses
            ]
        )

        # Build the tool_result turn.
        result_blocks = [
            result.to_api_block(tc["id"])
            for tc, result in zip(pending_tool_uses, tool_results)
        ]
        messages.append({"role": "user", "content": result_blocks})

    else:
        # Reached max_iterations.
        stop_reason = "max_iterations"

    return AgentRunResult(
        final_response=final_response,
        tool_calls=all_tool_calls,
        stop_reason=stop_reason,
        messages=messages,
    )
