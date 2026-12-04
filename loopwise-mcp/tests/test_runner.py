import asyncio
import hashlib
import json
import sys
from pathlib import Path

import pytest

from loopwise_mcp.runner import Runner


@pytest.fixture
def setup(tmp_path):
    executable = tmp_path / "fake-mzmine"
    executable.write_text(
        f"#!{sys.executable}\n"
        + """
import pathlib, sys, time
args = sys.argv[1:]
batch = pathlib.Path(args[args.index('-batch') + 1]).read_text()
print('fake CLI started', flush=True)
if '-cli-token' in args:
    print(sys.argv[-1], flush=True)
if batch == 'sleep':
    time.sleep(60)
if batch == 'fail':
    sys.exit(1)
if batch == 'timeout':
    sys.exit(124)
target = pathlib.Path(args[args.index('-output') + 1] + '.csv')
target.write_text('mz,intensity\\n100,42\\n')
"""
    )
    executable.chmod(0o755)
    root = tmp_path / "workspace"
    runner = Runner(root, executable, "test-secret-token")
    (root / "inputs" / "sample with spaces.mzML").write_text("synthetic input")
    (root / "templates" / "test.mzbatch").write_text("success")
    return runner


async def submit(runner, content="success", **kwargs):
    (runner.root / "templates" / "test.mzbatch").write_text(content)
    return await runner.submit(
        "test.mzbatch",
        hashlib.sha256(content.encode()).hexdigest(),
        ["sample with spaces.mzML"],
        **kwargs,
    )


async def test_success_and_persisted_results(setup):
    runner = setup
    run = await submit(runner)
    await runner.active
    assert runner.status(run["run_id"])["status"] == "succeeded"
    assert runner.artifacts(run["run_id"]) == [{"path": "result.csv", "bytes": 20}]
    assert "100,42" in runner.read_text(run["run_id"], "result.csv")["text"]
    assert "test-secret-token" not in runner.read_text(run["run_id"])["text"]
    log = (runner.run_dir(run["run_id"]) / "process.log").read_bytes()
    start = log.index(b"test-secret-token")
    assert runner.read_text(run["run_id"], offset=start + 5, limit=4)["text"] == "****"
    assert "test-secret-token" not in (runner.run_dir(run["run_id"]) / "run.json").read_text()
    await runner.close()
    reopened = Runner(runner.root, runner.executable)
    assert reopened.status(run["run_id"])["status"] == "succeeded"
    await reopened.close()


@pytest.mark.parametrize("content,status", [("fail", "failed"), ("timeout", "timed_out")])
async def test_exit_codes(setup, content, status):
    run = await submit(setup, content)
    await setup.active
    assert setup.status(run["run_id"])["status"] == status
    await setup.close()


async def test_cancel_and_busy(setup):
    run = await submit(setup, "sleep")
    with pytest.raises(ValueError, match="active"):
        await submit(setup)
    result = await setup.cancel(run["run_id"])
    assert result["status"] == "cancelled"
    assert setup.process is None
    next_run = await submit(setup)
    await setup.active
    assert setup.status(next_run["run_id"])["status"] == "succeeded"
    await setup.close()


async def test_watchdog_and_shutdown(setup):
    run = await submit(setup, "sleep", timeout_seconds=1)
    await asyncio.wait_for(setup.active, 20)
    assert setup.status(run["run_id"])["status"] == "timed_out"
    second = await submit(setup, "sleep")
    await setup.close()
    assert setup.status(second["run_id"])["status"] == "cancelled"


async def test_reject_changed_template_and_paths(setup, tmp_path):
    digest = setup.templates()[0]["sha256"]
    with pytest.raises(ValueError, match="changed"):
        await setup.submit("test.mzbatch", "old", ["sample with spaces.mzML"])
    outside = tmp_path / "outside.mzML"
    outside.write_text("private")
    (setup.root / "inputs" / "escape.mzML").symlink_to(outside)
    for name in ("../../outside.mzML", "escape.mzML", str(outside)):
        with pytest.raises(ValueError, match="relative"):
            await setup.submit("test.mzbatch", digest, [name])
    run = await submit(setup)
    await setup.active
    with pytest.raises(ValueError, match="relative"):
        setup.read_text(run["run_id"], "../workflow.mzbatch")
    await setup.close()


async def test_workspace_lock_and_interrupted_record(setup):
    with pytest.raises(RuntimeError, match="Another server"):
        Runner(setup.root, setup.executable)
    run = await submit(setup)
    await setup.active
    await setup.close()
    path = setup.run_dir(run["run_id"]) / "run.json"
    data = json.loads(path.read_text())
    data["status"] = "running"
    path.write_text(json.dumps(data))
    reopened = Runner(setup.root, setup.executable)
    assert reopened.status(run["run_id"])["status"] == "interrupted"
    await reopened.close()


async def test_missing_executable(setup):
    setup.executable = Path("/nonexistent/mzmine")
    with pytest.raises(ValueError, match="installed executable"):
        await submit(setup)
    await setup.close()
