from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from backend.datasets.jobs import ExportJobs
from backend.metadata import atomic_json


class ExportProgressTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.jobs = ExportJobs(folder)
        with patch("backend.datasets.jobs.subprocess.Popen") as launch:
            self.process = launch.return_value
            self.process.poll.return_value = None
            status = self.jobs.start(folder, [folder / "episode_0001"], 20)
            command = launch.call_args.args[0]
            self.progress = Path(command[command.index("--progress") + 1])
            self.log = Path(status["directory"]).with_suffix(".log")
        self.assertEqual(status["state"], "running")

    def test_frames_encoding_and_delayed_completion_poll(self):
        frames = {"stage": "frames", "frames_done": 4, "frames_total": 10}
        atomic_json(self.progress, frames)
        self.assertEqual(self.jobs.status()["progress"], frames)
        atomic_json(self.progress, {"stage": "encoding"})
        self.assertEqual(self.jobs.status()["progress"], {"stage": "encoding"})
        atomic_json(self.progress, {"stage": "finalizing", "finished_at": self.jobs.started + 8})
        self.assertTrue(self.jobs.busy())
        self.process.poll.return_value = 0
        with patch("backend.datasets.jobs.time.monotonic", return_value=self.jobs.started + 60):
            done = self.jobs.status()
        self.assertEqual((done["state"], done["elapsed_s"]), ("done", 8))
        self.assertNotIn("progress", done)
        self.assertFalse(self.progress.exists())

    def test_failed_export_preserves_error_and_clears_progress(self):
        atomic_json(self.progress, {"stage": "encoding"})
        self.log.write_text("export log\nencoding failed\n")
        self.process.poll.return_value = 1
        failed = self.jobs.status()
        self.assertEqual((failed["state"], failed["error"]), ("failed", "encoding failed"))
        self.assertNotIn("progress", failed)
        self.assertFalse(self.progress.exists())
