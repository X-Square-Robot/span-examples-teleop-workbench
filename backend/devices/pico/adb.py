"""Select a USB headset and own the lifetime of its ADB TCP forward."""
from contextlib import contextmanager
import socket
import subprocess


def _adb(*args):
    try:
        result = subprocess.run(
            ("adb", *args), capture_output=True, text=True, timeout=5, check=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("adb was not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("adb did not respond") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() or exc.stdout.strip()
        raise RuntimeError(detail or "adb operation failed") from exc
    return result.stdout


def _usb_device(serial):
    devices = [line.split() for line in _adb("devices", "-l").splitlines()[1:]]
    usb = [fields for fields in devices if len(fields) >= 2 and
           any(field.startswith("usb:") for field in fields[2:])]
    if serial:
        usb = [fields for fields in usb if fields[0] == serial]
    if len(usb) != 1:
        if len(usb) > 1:
            raise RuntimeError("Multiple USB devices detected. Select the headset with its ADB serial.")
        # Some adb backends omit the USB location before authorization.
        if any(len(fields) >= 2 and fields[1] == "unauthorized" and
               (not serial or fields[0] == serial) for fields in devices):
            raise RuntimeError("Authorize USB debugging on the headset")
        raise RuntimeError("No USB headset detected. Check the cable, USB permissions and ADB serial.")
    identity, state, *_ = usb[0]
    if state == "unauthorized":
        raise RuntimeError("Authorize USB debugging on the headset")
    if state != "device":
        raise RuntimeError(f"USB headset ADB state: {state}")
    return identity


@contextmanager
def usb_connection(serial, remote_port):
    if not 1 <= remote_port <= 65535:
        raise ValueError("Invalid headset data port")
    identity = _usb_device(serial)
    selection = ("-s", identity)
    port = int(_adb(*selection, "forward", "tcp:0", f"tcp:{remote_port}").strip())
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1) as connection:
            yield connection
    finally:
        try:
            _adb(*selection, "forward", "--remove", f"tcp:{port}")
        except RuntimeError:
            # A physically detached device may already have lost the forward.
            pass
