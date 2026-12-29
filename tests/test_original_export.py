import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from backend.datasets.original import OriginalExport


class OriginalExportTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.episode = self.folder / "episode_0001"
        self.episode.mkdir()
        (self.folder / "task.json").write_text('{"id":"test"}')
        (self.episode / "samples.jsonl").write_text('{"t":0}\n{"frame":"frames/000001.jpg"}\n')
        self.export = OriginalExport()
        self.addCleanup(self.export.close)

    def start(self, source):
        (self.episode / "episode.json").write_text(json.dumps({"source": source}))
        return self.export.start("test", self.folder, [self.episode])["id"]

    def finish(self, token):
        self.export.worker.join(timeout=5)
        status = self.export.status(token)
        self.assertEqual(status["state"], "done")
        self.assertEqual(status["processed"], status["total"])
        stream, filename, length = self.export.begin_download(token)
        contents = stream.read()
        self.assertEqual(len(contents), length)
        self.export.end_download(True)
        self.assertTrue(stream.closed)
        return filename, contents

    def test_demo_export_preserves_json_and_excludes_image_samples(self):
        token = self.start("demo")
        with self.assertRaises(ValueError):
            self.export.status("other-token")
        filename, contents = self.finish(token)
        self.assertEqual(filename, "SPAN-episodes.json")
        self.assertEqual(json.loads(contents), {"task": {"id": "test"}, "episodes": [
            {"meta": {"source": "demo"}, "samples": [{"t": 0}]},
        ]})

    def test_zip_progress_protects_only_selected_recordings(self):
        frames = self.episode / "frames"
        frames.mkdir()
        (frames / "000001.jpg").write_bytes(b"image")
        progress = Event()
        resume = Event()
        advance = self.export._advance

        def block_after_first_write(size):
            advance(size)
            progress.set()
            resume.wait(timeout=5)

        with patch.object(self.export, "_advance", side_effect=block_after_first_write):
            token = self.start("hardware")
            try:
                self.assertTrue(progress.wait(timeout=5))
                status = self.export.status(token)
                self.assertGreater(status["processed"], 0)
                self.assertLess(status["processed"], status["total"])
                self.assertTrue(self.export.protects(episodes=[self.episode]))
                self.assertTrue(self.export.protects(task="test"))
                self.assertFalse(self.export.protects(episodes=[self.folder / "episode_0002"]))
                with self.assertRaises(ValueError):
                    self.export.start("test", self.folder, [self.episode])
            finally:
                resume.set()
            filename, contents = self.finish(token)
        self.assertFalse(self.export.protects(task="test"))
        self.assertEqual(filename, "SPAN-episodes.zip")
        with ZipFile(io.BytesIO(contents)) as archive:
            self.assertIn("task.json", archive.namelist())
            self.assertEqual(archive.read("episode_0001/frames/000001.jpg"), b"image")

    def test_failed_job_releases_protection(self):
        (self.episode / "samples.jsonl").write_text("invalid JSON")
        with self.assertLogs("backend.datasets.original", level="ERROR"):
            token = self.start("demo")
            self.export.worker.join(timeout=5)
        self.assertEqual(self.export.status(token)["state"], "failed")
        self.assertFalse(self.export.protects(task="test"))
        with self.assertRaises(ValueError):
            self.export.begin_download(token)
