# Loopwise MZmine MCP

A small, independent Python MCP server around the MZmine CLI. It is not mzassist,
does not include its connector, and does not change MZmine's Java processing code.

The first version runs one local batch at a time over **stdio**, on Linux or macOS.
There is no Web UI, HTTP endpoint, distributed queue, or automatic parameter selection.

## Setup

Install a compatible MZmine release separately and verify its CLI with a real batch.
The adapter targets the documented 4.11 CLI options, including `-max-runtime`.
Official distributions require a valid MZmine user/license. Use an existing local
login, or set `MZMINE_CLI_TOKEN` for an authorized CLI token. This adapter neither
bundles MZmine nor bypasses its licensing.

From this directory:

```sh
uv sync --locked
mkdir -p /absolute/path/mzmine-workspace/{inputs,templates}
```

Place mzML data under `inputs/`. Export a tested `.mzbatch` workflow from your
installed MZmine version into `templates/`. Include the appropriate import and
export steps; setting `-output` alone does not create an export step. Configure
reference libraries in that template. No scientifically validated workflow is bundled.

```sh
export MZMINE_EXECUTABLE=/opt/mzmine/bin/mzmine
export MZMINE_WORKSPACE=/absolute/path/mzmine-workspace
uv run --locked loopwise-mzmine-mcp
```

The last command waits for an MCP client over stdin; it is not an interactive shell.
For an MCP client that accepts `mcpServers` configuration:

```json
{
  "mcpServers": {
    "loopwise-mzmine": {
      "command": "/absolute/path/to/uv",
      "args": ["run", "--locked", "--directory", "/absolute/path/to/mzmine/loopwise-mcp", "loopwise-mzmine-mcp"],
      "env": {
        "MZMINE_EXECUTABLE": "/opt/mzmine/bin/mzmine",
        "MZMINE_WORKSPACE": "/absolute/path/mzmine-workspace"
      }
    }
  }
}
```

Use your MCP client's supported secret mechanism for a CLI token. Do not commit it.

## Tools / contracts

| Tool | Arguments | Result |
| --- | --- | --- |
| `list_templates` | none | Template names and SHA256 hashes |
| `run_batch` | `template`, `template_sha256`, `inputs: string[]`, `timeout_seconds=3600`, `threads=2` | Run record immediately, including `run_id` |
| `get_run` | `run_id` | Persisted status, timestamps, parameters, exit code |
| `cancel_run` | `run_id` | Terminal run record after stopping the process |
| `list_artifacts` | `run_id` | Relative output filenames and sizes |
| `read_run_log` | `run_id`, `offset=0`, `limit=16384` | Text page, byte `next_offset`, `eof` |
| `read_artifact` | `run_id`, `path`, `offset=0`, `limit=16384` | CSV/TSV/TXT/JSON page, byte `next_offset`, `eof` |

Offsets are bytes; a page can split a UTF-8 character. Maximum page size is 64 KiB.
Errors use MCP tool error responses. Input filenames are relative to `inputs/`;
artifact paths are relative to that run's `output/`. Absolute paths and resolved
symlink escapes are rejected. The template hash rejects changes since discovery.
The client should obtain user approval before starting/cancelling runs or returning
measurements to a model. These are client-side consent expectations, not a server-side
human approval mechanism. MCP tool schemas are available through `tools/list`.

## Lifecycle and storage

Each run gets a UUID directory under `runs/`, holding `run.json`, a snapshot of the
batch, `inputs.txt`, `process.log`, `output/`, and `temp/`. Inputs are referenced, not
copied: keep them unchanged during execution. Record your installed MZmine version
alongside the experiment; the adapter records the executable path, not its binary hash.

States: `starting`, `running`, `succeeded`, `failed`, `timed_out`, `cancelled`,
`interrupted`. Success means exit code 0, not scientific validity or complete exports.
Additional submissions while busy are rejected. There is no automatic retry.

MZmine gets the requested runtime limit; the adapter allows ten additional seconds
for normal license cleanup before terminating the process group. Cancellation sends
SIGTERM and then SIGKILL after five seconds if needed. Partial files remain. Normal
MCP shutdown stops the active run. After a server crash, unfinished records become
`interrupted`; the adapter does **not** reattach or kill old PIDs. Check for surviving
MZmine processes before restarting after a hard kill. One server owns a workspace lock.

## Trust and deployment boundary

This is a local, single-user tool. Templates are trusted operator configuration:
batch XML can contain paths and processing steps outside the workspace. Path checks
on tool inputs are not an OS sandbox. Do not accept unreviewed templates from users
or an agent, and do not share one workspace between tenants.

The server launches argv directly without a shell. Protocol stdout stays separate
from child logs. CLI tokens are omitted from run metadata and redacted in text tool
responses. The child receives the token on its command line as required by the CLI;
local process inspection and raw log files can expose it. Keep the workspace private.
Treat logs and result previews as potentially sensitive research data.

A future container can run this adapter and a compatible Linux MZmine installation
with the workspace mounted as a volume (`docker run -i`, without `-t`, for stdio).
No container image or real MZmine integration has been validated by these tests.

## Verification

```sh
uv sync --locked
uv run --locked pytest
uv run --locked ruff check .
```

Tests use a synthetic fake CLI to cover process success/failure, timeout, cancellation,
busy rejection, path boundaries, persistence and MCP stdio discovery. They do not
validate MZmine algorithms, a real workflow, licensing or instrument data import.

References: [MZmine CLI](https://mzmine.github.io/mzmine_documentation/latest/commandline_tool.html),
[MCP Python SDK v1](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x).
The adapter pins the supported SDK v1 line; `uv.lock` records the tested dependency set.
