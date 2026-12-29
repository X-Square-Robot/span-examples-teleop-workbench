"""Receive PICO samples and deliver ordered input to the runtime."""
from collections import deque
from dataclasses import asdict
import threading
import time

from .pico import pico_connection


class VrInput:
    freshness = 0.5

    def __init__(self, serial=None, *, reader=None, connector=None):
        self.serial = serial
        self.reader = reader
        self.connector = pico_connection if connector is None else connector
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.worker = None
        self.state = "idle"
        self.error = None
        self.samples = {}
        self.rates = {side: deque() for side in ("left", "right")}
        self.pending = deque()
        self.replies = deque(maxlen=8)
        self.generation = 0

    def start(self):
        with self.lock:
            if self.worker is not None and self.worker.is_alive():
                if self.stop_event.is_set():
                    raise ValueError("Previous VR connection is still closing")
                return
            self.stop_event.clear()
            self._reset("connecting")
            self.worker = threading.Thread(target=self._run, name="vr-input", daemon=True)
            self.worker.start()

    def _reset(self, state, error=None):
        self.generation += 1
        self.state, self.error = state, error
        self.samples.clear()
        for times in self.rates.values():
            times.clear()
        self.replies.clear()

    def stop(self):
        with self.lock:
            self.stop_event.set()
            self._reset("stopping" if self.worker and self.worker.is_alive() else "idle")

    def close(self):
        self.stop()
        if self.worker is not None:
            self.worker.join()

    def drain(self):
        with self.lock:
            frames, self.pending = self.pending, deque()
            return frames

    def vibrate(self, side, generation, cue):
        with self.lock:
            if self.state == "receiving" and generation == self.generation:
                self.replies.append((side, time.monotonic(), cue))

    def discard_haptics(self):
        with self.lock:
            self.replies.clear()

    def _receive(self, sample):
        with self.lock:
            if self.stop_event.is_set():
                return []
            if len(self.pending) >= 2048:
                raise RuntimeError("PICO input backlog exceeded")
            self.state, self.error = "receiving", None
            self.samples[sample.hand] = sample
            self.pending.append((self.generation, sample))
            now = sample.received_monotonic
            times = self.rates[sample.hand]
            if sample.tracking_valid:
                times.append(now)
            while times and now - times[0] > 1:
                times.popleft()
            replies = []
            for _ in range(len(self.replies)):
                side, created, cue = self.replies.popleft()
                if now - created <= 0.3:
                    if side == sample.hand:
                        replies.append(cue)
                    else:
                        self.replies.append((side, created, cue))
            return replies

    def _run(self):
        while not self.stop_event.is_set():
            try:
                with self.connector(self.serial) as connection:
                    while not self.stop_event.is_set():
                        sample = self.reader(connection) if self.reader else connection.read()
                        for cue in self._receive(sample):
                            connection.vibrate(sample, *cue)
            except (OSError, RuntimeError, ValueError) as exc:
                with self.lock:
                    if not self.stop_event.is_set():
                        self._reset("unavailable", str(exc))
                self.stop_event.wait(1)

    def status(self):
        with self.lock:
            if self.state == "stopping" and not self.worker.is_alive():
                self.state = "idle"
            now = time.monotonic()
            controllers = {}
            for side in ("left", "right"):
                sample = self.samples.get(side)
                age = now - sample.received_monotonic if sample else None
                times = self.rates[side]
                while times and now - times[0] > 1:
                    times.popleft()
                controllers[side] = None if sample is None else {
                    **asdict(sample),
                    "tracking_valid": sample.tracking_valid and age <= self.freshness,
                    "age_ms": round(age * 1000),
                    "input_hz": round((len(times) - 1) / (times[-1] - times[0]), 1)
                    if len(times) > 1 and times[-1] > times[0] else 0,
                }
            latest = max((sample.received_monotonic for sample in self.samples.values()), default=None)
            age = now - latest if latest is not None else None
            return {
                "state": "stale" if self.state == "receiving" and age > self.freshness else self.state,
                "error": self.error, "generation": self.generation,
                "age_ms": round(age * 1000) if age is not None else None,
                "source_timestamp_ms": None,
                "controllers": controllers,
            }
