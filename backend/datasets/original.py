"""Package one original recording export without holding the workbench disk lock."""

import json
import logging
from secrets import token_urlsafe
from tempfile import TemporaryFile
from threading import Event, Lock, Thread
from zipfile import ZipFile, ZIP_STORED

from backend.metadata import read_json


ORIGINAL_ZIP = "SPAN-episodes.zip"


class OriginalExport:
    def __init__(self):
        self.lock = Lock()
        self.stop = Event()
        self.worker = None
        self.job = None
        self.archive = None
        self.downloads = 0

    def start(self, task, folder, episodes):
        with self.lock:
            if self.stop.is_set() or self.downloads or (self.job and self.job["state"] == "running"):
                raise ValueError("原始录制正在导出，请稍候。")
            self._close_archive()
            token = token_urlsafe(24)
            self.job = {"id": token, "state": "running", "total": 0, "processed": 0,
                        "task": task, "episodes": frozenset(episodes)}
            self.worker = Thread(target=self._build, args=(folder, episodes), name="original-export")
            self.worker.start()
            return {"id": token}

    def protects(self, task=None, episodes=()):
        with self.lock:
            return bool(self.job and self.job["state"] == "running" and
                        (task == self.job["task"] or self.job["episodes"].intersection(episodes)))

    def status(self, token):
        with self.lock:
            self._check(token)
            return {key: value for key, value in self.job.items() if key not in ("task", "episodes")}

    def _check(self, token):
        if not self.job or self.job["id"] != token:
            raise ValueError("原始录制导出已失效，请重新导出。")

    def begin_download(self, token):
        with self.lock:
            self._check(token)
            if self.downloads or self.job["state"] != "done" or self.archive is None:
                raise ValueError("原始录制暂无可下载文件。")
            self.archive.seek(0)
            self.downloads += 1
            return self.archive, self.job["filename"], self.job["size"]

    def end_download(self, success):
        with self.lock:
            self.downloads -= 1
            if success or self.stop.is_set():
                self._close_archive()

    def _close_archive(self):
        if self.archive is not None:
            self.archive.close()
            self.archive = None

    def _advance(self, size):
        if self.stop.is_set():
            raise InterruptedError("workbench stopped")
        with self.lock:
            self.job["processed"] += size

    def _build(self, folder, episodes):
        archive = None
        try:
            metadata = [read_json(episode / "episode.json") for episode in episodes]
            demo = all(item["source"] == "demo" for item in metadata)
            manifest = folder / "task.json"
            if demo:
                files = [episode / "samples.jsonl" for episode in episodes]
            else:
                files = [manifest, *(file for episode in episodes for file in episode.rglob("*")
                                     if not file.is_symlink() and file.is_file())]
            total = sum(file.stat().st_size for file in files)
            with self.lock:
                self.job["total"] = total
            archive = TemporaryFile()
            if demo:
                self._write_json(archive, manifest, files, metadata)
            else:
                with ZipFile(archive, "w", ZIP_STORED) as zip_file:
                    for file in files:
                        with file.open("rb") as source, zip_file.open(
                            file.relative_to(folder).as_posix(), "w", force_zip64=True,
                        ) as target:
                            while chunk := source.read(1024 * 1024):
                                target.write(chunk)
                                self._advance(len(chunk))
            with self.lock:
                self.archive, archive = archive, None
                self.job.update(state="done", size=self.archive.tell(),
                                filename="SPAN-episodes.json" if demo else ORIGINAL_ZIP)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            if not self.stop.is_set():
                logging.getLogger(__name__).exception("Original recording export failed")
            with self.lock:
                self.job.update(state="failed", error="原始录制导出失败，请检查终端日志。")
        finally:
            if archive is not None:
                archive.close()

    def _write_json(self, archive, manifest, files, metadata):
        def write(value):
            archive.write(json.dumps(value, ensure_ascii=False, allow_nan=False).encode())

        archive.write(b'{"task":')
        write(read_json(manifest))
        archive.write(b',"episodes":[')
        for index, (file, item) in enumerate(zip(files, metadata)):
            if index:
                archive.write(b",")
            archive.write(b'{"meta":')
            write(item)
            archive.write(b',"samples":[')
            first = True
            with file.open("rb") as source:
                for line in source:
                    row = json.loads(line)
                    if not row.get("frame"):
                        if not first:
                            archive.write(b",")
                        write(row)
                        first = False
                    self._advance(len(line))
            archive.write(b"]}")
        archive.write(b"]}")

    def close(self):
        self.stop.set()
        if self.worker is not None:
            self.worker.join()
        with self.lock:
            if not self.downloads:
                self._close_archive()
