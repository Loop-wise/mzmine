"""Single-job, local MZmine process lifecycle and persisted run records."""

import asyncio
import fcntl
import hashlib
import json
import os
import re
import signal
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4


def now() -> str:
    return datetime.now(UTC).isoformat()


def within(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if Path(relative).is_absolute() or not path.is_relative_to(root.resolve()):
        raise ValueError("Path must be relative and remain inside the configured directory")
    return path


class Runner:
    def __init__(self, root: Path, executable: Path, token: str | None = None):
        self.root = root.resolve()
        self.executable = executable.resolve()
        self.token = token
        for name in ("inputs", "templates", "runs"):
            (self.root / name).mkdir(parents=True, exist_ok=True)
        self.lock_file = (self.root / ".server.lock").open("w")
        try:
            fcntl.flock(self.lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lock_file.close()
            raise RuntimeError("Another server owns this workspace") from None
        self.active: asyncio.Task | None = None
        self.active_id: str | None = None
        self.process: asyncio.subprocess.Process | None = None
        for record in (self.root / "runs").glob("*/run.json"):
            data = json.loads(record.read_text())
            if data["status"] in ("starting", "running"):
                data.update(status="interrupted", finished_at=now())
                self.save(data)

    def save(self, data: dict) -> None:
        path = self.root / "runs" / data["run_id"] / "run.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, indent=2))
        temporary.replace(path)

    def run_dir(self, run_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ValueError("Invalid run ID")
        directory = self.root / "runs" / run_id
        if not directory.is_dir():
            raise ValueError("Unknown run ID")
        return directory

    def status(self, run_id: str) -> dict:
        return json.loads((self.run_dir(run_id) / "run.json").read_text())

    def templates(self) -> list[dict]:
        result = []
        root = self.root / "templates"
        for path in sorted(root.glob("*.mzbatch")):
            if path.resolve().is_relative_to(root) and path.is_file():
                result.append(
                    {"name": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                )
        return result

    async def submit(
        self,
        template: str,
        template_sha256: str,
        inputs: list[str],
        timeout_seconds: int = 3600,
        threads: int = 2,
    ) -> dict:
        if self.active and not self.active.done():
            raise ValueError("A run is active; wait or cancel it before submitting another")
        if not self.executable.is_file() or not os.access(self.executable, os.X_OK):
            raise ValueError("MZMINE_EXECUTABLE must point to an installed executable")
        if not 1 <= timeout_seconds <= 86400 or not 1 <= threads <= 32:
            raise ValueError("Timeout must be 1–86400 seconds and threads 1–32")
        if not inputs or len(inputs) > 1000:
            raise ValueError("Provide 1–1000 input files")
        batch = within(self.root / "templates", template)
        if batch.suffix != ".mzbatch" or not batch.is_file():
            raise ValueError("Select an existing .mzbatch template")
        content = batch.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if digest != template_sha256:
            raise ValueError("Template changed; list templates and review the current version")
        paths = []
        for name in inputs:
            path = within(self.root / "inputs", name)
            if not path.is_file() or path.suffix.lower() != ".mzml":
                raise ValueError("This MVP accepts existing mzML files only")
            if "\n" in str(path) or "\r" in str(path):
                raise ValueError("Input filenames cannot contain line breaks")
            paths.append(path)
        run_id = uuid4().hex
        directory = self.root / "runs" / run_id
        directory.mkdir()
        (directory / "output").mkdir()
        (directory / "temp").mkdir()
        (directory / "workflow.mzbatch").write_bytes(content)
        (directory / "inputs.txt").write_text("\n".join(map(str, paths)) + "\n")
        data = {
            "run_id": run_id,
            "status": "starting",
            "created_at": now(),
            "template": template,
            "template_sha256": digest,
            "inputs": inputs,
            "timeout_seconds": timeout_seconds,
            "threads": threads,
            "executable": str(self.executable),
            "exit_code": None,
        }
        self.save(data)
        self.active_id = run_id
        self.active = asyncio.create_task(self.execute(data))
        return data.copy()

    async def stop_process(self) -> None:
        if self.process and self.process.returncode is None:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            try:
                await asyncio.wait_for(self.process.wait(), timeout=5)
            except TimeoutError:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await self.process.wait()

    async def execute(self, data: dict) -> None:
        directory = self.run_dir(data["run_id"])
        command = [
            str(self.executable),
            "-batch",
            str(directory / "workflow.mzbatch"),
            "-input",
            str(directory / "inputs.txt"),
            "-output",
            str(directory / "output" / "result"),
            "-temp",
            str(directory / "temp"),
            "-threads",
            str(data["threads"]),
            "-max-runtime",
            f"{data['timeout_seconds']}s",
        ]
        if self.token:
            command.extend(["-cli-token", self.token])
        try:
            with (directory / "process.log").open("wb") as log:
                # Do not use a shell; a batch template is trusted operator configuration.
                self.process = await asyncio.create_subprocess_exec(
                    *command, stdout=log, stderr=log, cwd=directory, start_new_session=True
                )
                data.update(status="running", started_at=now())
                self.save(data)
                try:
                    # Allow MZmine to return its license before the adapter enforces a stop.
                    code = await asyncio.wait_for(self.process.wait(), data["timeout_seconds"] + 10)
                    data.update(
                        exit_code=code,
                        status=(
                            "succeeded" if code == 0 else "timed_out" if code == 124 else "failed"
                        ),
                    )
                except TimeoutError:
                    await self.stop_process()
                    data.update(status="timed_out", exit_code=self.process.returncode)
        except asyncio.CancelledError:
            await self.stop_process()
            data.update(
                status="cancelled", exit_code=self.process.returncode if self.process else None
            )
        except (OSError, ValueError, RuntimeError) as exc:
            await self.stop_process()
            message = str(exc)
            if self.token:
                message = message.replace(self.token, "[REDACTED]")
            data.update(status="failed", error=message)
        finally:
            data["finished_at"] = now()
            self.save(data)
            self.process = None

    async def cancel(self, run_id: str) -> dict:
        data = self.status(run_id)
        if run_id == self.active_id and self.active and not self.active.done():
            # Allow execute() to enter its cleanup block before cancelling a new task.
            while self.process is None and not self.active.done():
                await asyncio.sleep(0.01)
            if not self.active.done():
                self.active.cancel()
            await self.active
            data = self.status(run_id)
        return data

    def artifacts(self, run_id: str) -> list[dict]:
        root = self.run_dir(run_id) / "output"
        return [
            {"path": str(path.relative_to(root)), "bytes": path.stat().st_size}
            for path in sorted(root.rglob("*"))
            if path.is_file() and path.resolve().is_relative_to(root)
        ]

    def read_text(
        self, run_id: str, artifact: str | None = None, offset: int = 0, limit: int = 16384
    ) -> dict:
        if offset < 0 or not 1 <= limit <= 65536:
            raise ValueError("Offset must be nonnegative; limit must be 1–65536 bytes")
        directory = self.run_dir(run_id)
        path = within(directory / "output", artifact) if artifact else directory / "process.log"
        if not path.is_file():
            raise ValueError("File not available yet")
        if artifact and path.suffix.lower() not in (".csv", ".tsv", ".txt", ".json"):
            raise ValueError("Only CSV, TSV, TXT and JSON previews are supported")
        with path.open("rb") as stream:
            # Include overlap so a token straddling a page boundary is still redacted.
            overlap = len(self.token.encode()) if self.token else 0
            start = max(0, offset - overlap)
            stream.seek(start)
            chunk = stream.read(limit + offset - start + overlap)
        if self.token:
            secret = self.token.encode()
            chunk = chunk.replace(secret, b"*" * len(secret))
        raw = chunk[offset - start : offset - start + limit]
        return {
            "text": raw.decode("utf-8", errors="replace"),
            "next_offset": offset + len(raw),
            "eof": offset + len(raw) >= path.stat().st_size,
        }

    async def close(self) -> None:
        if self.active_id:
            await self.cancel(self.active_id)
        self.lock_file.close()
