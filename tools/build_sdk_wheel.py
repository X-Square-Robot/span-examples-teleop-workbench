"""Build the span_sdk Python binding against a matching native SDK install."""
import argparse
import os
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-source", type=Path,
                        default=Path(__file__).resolve().parents[2] / "span-sdk")
    parser.add_argument("--sdk-install", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    source, install, output = (value.resolve() for value in
                               (args.sdk_source, args.sdk_install, args.output))
    if not (install / "include" / "span_sdk" / "arm_controller.h").is_file():
        parser.error(f"Missing headers in the SPAN SDK installation: {install}")
    prefixes = [str(install)]
    if os.environ.get("CMAKE_PREFIX_PATH"):
        prefixes.append(os.environ["CMAKE_PREFIX_PATH"])
    env = {**os.environ, "SPAN_SDK_ROOT": str(install),
           "CMAKE_PREFIX_PATH": os.pathsep.join(prefixes)}
    subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--wheel-dir", str(output),
                    str(source)], env=env, check=True)


if __name__ == "__main__":
    main()
