"""Run one asynchronous local export at a time."""
from contextlib import suppress
import os
import re
import subprocess
import sys
import time
import uuid

from backend.metadata import read_json


class ExportJobs:
    def __init__(self, project):
        self.project = project
        self.job = None
        self.process = None

    def status(self):
        if self.job is None:
            return {"state": "idle"}
        if self.process is not None:
            code = self.process.poll()
            # The first poll can precede the worker's first progress update.
            with suppress(OSError, ValueError):
                self.job["progress"] = read_json(self.progress_path)
            end = self.job.get("progress", {}).get("finished_at", time.monotonic())
            self.job["elapsed_s"] = int(end - self.started)
            if code is not None:
                self._finish(code)
        return {**self.job, "directory": str(self.job["directory"])}

    def _finish(self, code):
        self.process = None
        self.job["state"] = "done" if code == 0 else "failed"
        self.job.pop("progress", None)
        with suppress(OSError):
            self.progress_path.unlink(missing_ok=True)
        if code != 0:
            log = self.job["directory"].with_suffix(".log")
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 4096))
                lines = stream.read().decode("utf-8", "replace").strip().splitlines()
            self.job["error"] = lines[-1] if lines else "LeRobot 导出失败。"

    def busy(self):
        return self.status()["state"] == "running"

    def start(self, folder, episodes, fps):
        if self.busy():
            raise ValueError("正在导出，请等待当前作业结束。")
        if type(fps) is not int or not 1 <= fps <= 30:
            raise ValueError("导出频率须为 1–30 FPS。")
        identifier = uuid.uuid4().hex[:12]
        output = folder / "exports" / f"lerobot-{identifier}"
        output.parent.mkdir(exist_ok=True)
        export_python = self.project / ".local" / "export-venv" / "bin" / "python"
        use_venv = os.access(export_python, os.X_OK)
        interpreter = str(export_python) if use_venv else sys.executable
        env = {**os.environ, "HF_HUB_OFFLINE": "1", "HF_DATASETS_OFFLINE": "1"}
        if use_venv:
            env.pop("PYTHONHOME", None)
            env.pop("PYTHONPATH", None)
        self.progress_path = output.with_suffix(".progress.json")
        self.started = time.monotonic()
        command = [interpreter, "-m", "backend.datasets.lerobot_export", "--output", str(output),
                   "--progress", str(self.progress_path),
                   "--fps", str(fps), *(str(episode) for episode in episodes)]
        with output.with_suffix(".log").open("xb") as log:
            self.process = subprocess.Popen(
                command, cwd=self.project,
                env=env,
                stdout=log, stderr=subprocess.STDOUT,
            )
        self.job = {"id": identifier, "state": "running", "directory": output, "error": None}
        return self.status()

    def open(self, folder, identifier):
        if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{12}", identifier):
            raise ValueError("导出编号无效。")
        root = folder / "exports" / f"lerobot-{identifier}"
        if root.is_symlink() or not (root / "meta" / "info.json").is_file():
            raise ValueError("所选导出尚未完成。")
        result = subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(root)],
                                capture_output=True, timeout=5)
        if result.returncode:
            raise ValueError(f"请在文件管理器中打开 {root}")
        return {"directory": str(root)}

    def close(self):
        if self.busy():
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.status()
