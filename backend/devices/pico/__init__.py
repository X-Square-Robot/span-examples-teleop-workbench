"""Line-delimited input and haptic commands for SPAN VR Input."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import math
import time

from .adb import usb_connection

PORT = 18765
MAX_LINE = 4096


@dataclass(frozen=True)
class Sample:
    hand: str
    seq: int
    tracking_valid: bool
    position: tuple
    rotation_xyzw: tuple
    grip: bool
    trigger: float
    primary: bool
    secondary: bool
    haptics: bool
    haptic_max_gap_ms: int
    received_monotonic: float


def vector(data, key, size):
    values = data.get(key)
    if not isinstance(values, list) or len(values) != size or any(
        type(value) not in (int, float) or not math.isfinite(value) for value in values
    ):
        raise ValueError(f"Invalid PICO vector: {key}")
    return tuple(values)


def decode_sample(line):
    data = json.loads(line)
    if not isinstance(data, dict) or type(data.get("v")) is not int or data["v"] != 1:
        raise ValueError("Unsupported PICO input protocol")
    hand, seq = data.get("hand"), data.get("seq")
    if hand not in ("left", "right") or type(seq) is not int or not 0 <= seq < 2**63:
        raise ValueError("Invalid PICO hand or sequence")
    for key in ("tracked", "grip", "primary", "secondary"):
        if type(data.get(key)) is not bool:
            raise ValueError(f"Invalid PICO button or tracking state: {key}")
    trigger = data.get("trigger")
    if type(trigger) not in (int, float) or not 0 <= trigger <= 1:
        raise ValueError("Invalid PICO trigger")
    position = vector(data, "pos", 3)
    rotation = vector(data, "rot", 4)
    norm = math.hypot(*rotation)
    if data["tracked"] and not 0.5 <= norm <= 1.5:
        raise ValueError("Invalid tracked PICO rotation")
    rotation = tuple(value / norm for value in rotation) if data["tracked"] else (0, 0, 0, 1)
    gap = data.get("haptic_max_gap_ms", 200)
    if type(gap) is not int or gap < 0:
        gap = 200
    return Sample(hand, seq, data["tracked"], position, rotation, data["grip"], trigger,
                  data["primary"], data["secondary"], data.get("haptics") is True, gap,
                  time.monotonic())


class PicoConnection:
    def __init__(self, sock):
        self.sock = sock
        self.buffer = bytearray()
        self.sequences = {}

    def read(self, timeout=0.5):
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out reading PICO input")
            end = self.buffer.find(b"\n")
            if end > MAX_LINE or (end < 0 and len(self.buffer) > MAX_LINE):
                raise ValueError("PICO input line is too large")
            if end >= 0:
                line = bytes(self.buffer[:end])
                del self.buffer[:end + 1]
                sample = decode_sample(line)
                if sample.seq > self.sequences.get(sample.hand, -1):
                    self.sequences[sample.hand] = sample.seq
                    return sample
                continue
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(MAX_LINE)
            if not chunk:
                raise ConnectionError("PICO input connection closed")
            self.buffer.extend(chunk)

    def vibrate(self, sample, amplitude, duration_ms, gap_ms, count):
        if not sample.tracking_valid or not sample.haptics:
            return
        command = dict(v=1, hand=sample.hand, seq=sample.seq, amplitude=amplitude,
                       duration_ms=duration_ms, gap_ms=min(gap_ms, sample.haptic_max_gap_ms),
                       count=count)
        self.sock.settimeout(0.1)
        self.sock.sendall(json.dumps(command).encode() + b"\n")


@contextmanager
def pico_connection(serial=None):
    with usb_connection(serial, remote_port=PORT) as sock:
        yield PicoConnection(sock)
