"""MCP stdio entry point. MZmine output never goes to protocol stdout."""

import os
from contextlib import asynccontextmanager
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from loopwise_mcp.runner import Runner


def create_server(root: Path, executable: Path, token: str | None = None) -> FastMCP:
    runner = Runner(root, executable, token)

    @asynccontextmanager
    async def lifespan(server):
        try:
            yield
        finally:
            await runner.close()

    server = FastMCP(
        "Loopwise MZmine",
        lifespan=lifespan,
        instructions="Run reviewed MZmine batch templates locally. Ask the user before "
        "starting or cancelling analysis or sharing measurements. A successful process "
        "exit does not establish scientific validity. This is not official mzassist.",
    )

    @server.tool()
    def list_templates() -> list[dict]:
        """List operator-installed batch templates and SHA256 hashes. No templates are bundled."""
        return runner.templates()

    @server.tool()
    async def run_batch(
        template: str,
        template_sha256: str,
        inputs: list[str],
        timeout_seconds: int = 3600,
        threads: int = 2,
    ) -> dict:
        """Start a reviewed template on mzML paths relative to inputs/. Returns immediately.

        Confirm the selected workflow and input files with the user first. Supply the hash
        from list_templates. Only one job can run; additional jobs are rejected, not queued.
        """
        return await runner.submit(template, template_sha256, inputs, timeout_seconds, threads)

    @server.tool()
    def get_run(run_id: str) -> dict:
        """Read persisted status and execution metadata; there is no inferred progress percentage."""
        return runner.status(run_id)

    @server.tool()
    async def cancel_run(run_id: str) -> dict:
        """Stop the active process group. Completed/partial output remains; this is not undo."""
        return await runner.cancel(run_id)

    @server.tool()
    def list_artifacts(run_id: str) -> list[dict]:
        """List files under this run's output directory. Running/failed jobs may have partial files."""
        return runner.artifacts(run_id)

    @server.tool()
    def read_run_log(run_id: str, offset: int = 0, limit: int = 16384) -> dict:
        """Read a bounded log page. Logs can contain sample metadata; obtain sharing consent."""
        return runner.read_text(run_id, offset=offset, limit=limit)

    @server.tool()
    def read_artifact(run_id: str, path: str, offset: int = 0, limit: int = 16384) -> dict:
        """Read a bounded text artifact page after consent to share measurements with the model."""
        return runner.read_text(run_id, path, offset, limit)

    return server


def main() -> None:
    try:
        root = Path(os.environ["MZMINE_WORKSPACE"])
        executable = Path(os.environ["MZMINE_EXECUTABLE"])
    except KeyError as exc:
        raise SystemExit(f"Set required environment variable {exc.args[0]}") from None
    if not root.is_absolute() or not executable.is_absolute():
        raise SystemExit("MZMINE_WORKSPACE and MZMINE_EXECUTABLE must be absolute paths")
    create_server(root, executable, os.environ.get("MZMINE_CLI_TOKEN")).run(transport="stdio")


if __name__ == "__main__":
    main()
