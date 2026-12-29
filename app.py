#!/usr/bin/env python3
"""Start the SPAN workbench on the local machine."""
import argparse
import errno
from http.server import ThreadingHTTPServer
import json
from ipaddress import IPv4Address
from pathlib import Path
import secrets
import shutil
import signal
import sys
import threading
import urllib.request
import webbrowser

from backend.api.http import Handler, SERVICE_ID
from backend.datasets.jobs import ExportJobs
from backend.datasets.original import OriginalExport
from backend.devices.sdk import SdkConfigError, check_sdk, default_camera
from backend.devices.vr import VrInput
from backend.runtime import Runtime
from backend.tasks.repository import Tasks


ROOT = Path(__file__).resolve().parent


def main():
    title = "SPAN VR Teleoperation and Data Capture Workbench"
    args=argparse.ArgumentParser(description=title)
    args.add_argument("--port",type=int,default=8736)
    args.add_argument("--no-browser",action="store_true")
    args.add_argument("--bind", type=IPv4Address, default=IPv4Address("127.0.0.1"),
                      help="Listen on a specific local IPv4 address. LAN mode requires browser login by default.")
    args.add_argument("--lan-demo", action="store_true",
                      help="Allow unauthenticated LAN access to an isolated demo workspace.")
    args.add_argument("--can",default="can1")
    args.add_argument("--camera", default=default_camera(), help="V4L2 path on Linux or AVFoundation ID on macOS")
    args.add_argument("--check-sdk", action="store_true", help="Check SDK version and resources without opening hardware")
    args.add_argument("--urdf",default="")
    args.add_argument("--gripper-urdf")
    args.add_argument("--gripper",choices=["Rm001G1Dvt1","Rm001G1Sf1","Fx001HEvt1"],default="Rm001G1Dvt1")
    args.add_argument("--arm-type", choices=["HyV1", "HyV2", "JqlHyV2"], default="JqlHyV2")
    args.add_argument("--device-config", help="Local SKU hardware JSON")
    args.set_defaults(joint_bounds=None, max_joint_step=None, vr_config=None)
    args.add_argument("--vr-adb-serial", help="USB headset ADB serial when several devices are connected")
    opts=args.parse_args()
    if opts.check_sdk:
        try:
            print(json.dumps(check_sdk(opts.device_config), ensure_ascii=False, indent=2))
        except (OSError, ValueError, RuntimeError) as exc:
            detail = exc.diagnostic if isinstance(exc, SdkConfigError) else str(exc)
            args.exit(1, f"{detail}\n")
        return
    if opts.bind.is_unspecified or opts.bind.is_multicast:
        args.error("--bind requires a specific interface address, such as 192.0.2.10")
    host = str(opts.bind)
    lan_mode = not opts.bind.is_loopback
    if opts.lan_demo and not lan_mode:
        args.error("--lan-demo requires a LAN address in --bind")
    url = f"http://{host}:{opts.port}/"
    try:
        server = ThreadingHTTPServer((host, opts.port), Handler)
    except OSError as exc:
        if not lan_mode:
            try:
                with urllib.request.urlopen(url + "api/info", timeout=1) as previous:
                    running = json.load(previous).get("id") == SERVICE_ID
            except (OSError, ValueError):
                running = False
            if running:
                if not opts.no_browser:
                    webbrowser.open(url)
                print(f"{title} is already running at {url}")
                return
        raise SystemExit(f"Cannot listen on {host}:{opts.port}. Check the local IP address and port availability: {exc}") from exc
    # One recording writer per project, even if multiple ports are requested.
    state_root = ROOT / ".local"
    state_root.mkdir(exist_ok=True)
    lease = (state_root / "instance.lock").open("a+b")
    try:
        if sys.platform == "win32":
            import msvcrt
            if lease.tell() == 0:
                lease.write(b"\0")
                lease.flush()
            lease.seek(0)
            msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        lease.close()
        server.server_close()
        if exc.errno not in (errno.EACCES, errno.EAGAIN):
            raise
        raise SystemExit("The workbench is already running for this project.")
    if opts.lan_demo:
        demo_root = state_root / "lan-demo"
        demo_root.mkdir(exist_ok=True)
        tasks = Tasks(demo_root)
        opts.capture_settings = demo_root / "capture_settings.json"
        if not opts.capture_settings.exists():
            shutil.copyfile(ROOT / "capture_settings.json", opts.capture_settings)
    else:
        tasks = Tasks(ROOT)
        opts.capture_settings = ROOT / "capture_settings.json"
    server.project = ROOT
    port = server.server_port
    server.allowed_hosts = {f"{host}:{port}"}
    if host == "127.0.0.1":
        server.allowed_hosts.add(f"localhost:{port}")
    server.key=secrets.token_hex(24)
    server.disk=threading.RLock()
    server.tasks,server.args=tasks,opts
    server.exports=ExportJobs(ROOT)
    server.original_export = OriginalExport()
    server.vr=VrInput(opts.vr_adb_serial)
    server.run=Runtime(ROOT,tasks,opts,server.vr)
    def stop(*_):
        threading.Thread(target=server.shutdown,daemon=True).start()
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGINT,stop)
    url = f"http://{host}:{port}/"
    print(f"{title}: {url} (demo device by default)", flush=True)
    if opts.lan_demo:
        print("LAN demo mode uses a separate data directory and requires no login.", flush=True)
    elif (server.run.vr_profile()
          and (server.run.device.vr_configured or server.run.preferred_control_mode() == "vr")):
        try:
            server.vr.start()
        except ValueError as exc:
            print(f"VR auto-connect failed: {exc}", file=sys.stderr, flush=True)
    if not opts.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    finally:
        try:
            server.vr.close()
        finally:
            try:
                server.run.close()
            finally:
                try:
                    server.original_export.close()
                    server.exports.close()
                finally:
                    server.server_close()
        lease.close()


if __name__=="__main__":
    main()
