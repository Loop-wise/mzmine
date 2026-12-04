import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def test_stdio_discovery_and_validation(tmp_path):
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "loopwise_mcp.server"],
        env={
            **os.environ,
            "MZMINE_WORKSPACE": str(tmp_path),
            "MZMINE_EXECUTABLE": "/not/installed/mzmine",
        },
    )
    async with stdio_client(parameters) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = await session.list_tools()
        assert {tool.name for tool in tools.tools} == {
            "list_templates",
            "run_batch",
            "get_run",
            "cancel_run",
            "list_artifacts",
            "read_run_log",
            "read_artifact",
        }
        result = await session.call_tool("list_templates", {})
        assert not result.isError
        invalid = await session.call_tool("get_run", {"run_id": "../escape"})
        assert invalid.isError
