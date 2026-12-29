import argparse
from dataclasses import asdict
import json
import sys

from . import pico_connection


def main():
    parser = argparse.ArgumentParser(description="Verify PICO USB/ADB input on SPAN")
    parser.add_argument("--serial", help="ADB serial of the USB headset")
    parser.add_argument("--frames", type=int, default=1, help="Number of frames to read")
    args = parser.parse_args()
    if args.frames < 1:
        parser.error("--frames must be positive")
    try:
        with pico_connection(args.serial) as connection:
            for _ in range(args.frames):
                print(json.dumps(asdict(connection.read())))
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"VR input error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
