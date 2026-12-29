"""Local HTTP API and static Web UI delivery."""
import hmac
from http.server import BaseHTTPRequestHandler
import json
import mimetypes
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
import zipfile

from backend.datasets.original import ORIGINAL_ZIP
from backend.devices.sdk import SDK_TAG
from backend.metadata import read_json
from tools.setup_i18n import saved_language_with_revision


SERVICE_ID = "span-vr-workbench-v1"


class Handler(BaseHTTPRequestHandler):
    def reply(self, data, mime="application/json", status=200):
        if mime == "application/json":
            data = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control", "private, max-age=86400"
                         if status == 200 and self.path.startswith("/vendor/") else "no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY")
        self.end_headers()
        self.wfile.write(data)

    def check_host(self):
        return self.headers.get("Host") in self.server.allowed_hosts

    def dispatch(self, method):
        if not self.check_host():
            return self.reply({"error":"此访问地址未获授权。"},status=403)
        try:
            if method == "POST":
                origin = self.headers.get("Origin")
                if (origin and origin != "http://" + self.headers["Host"]) or not hmac.compare_digest(self.headers.get("X-Workbench-Key",""),self.server.key):
                    return self.reply({"error":"请从本机工作台发起操作。"},status=403)
                size = int(self.headers.get("Content-Length",0))
                if size < 0 or size>65536:
                    raise ValueError("请求过大。")
                return self.post(urlsplit(self.path).path,json.loads(self.rfile.read(size) or b"{}"))
            return self.get(urlsplit(self.path).path)
        except (BrokenPipeError,ConnectionResetError):
            pass
        except (ValueError,KeyError,OSError,RuntimeError,TypeError) as e:
            self.reply({"error":str(e)},status=400)
        except Exception as e:
            print("Request error:",repr(e),file=sys.stderr)
            self.reply({"error":"操作未完成，请检查终端日志。"},status=500)

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def get(self, path):
        s=self.server
        original = re.fullmatch(r"/api/original-export/([\w-]+)(/download)?", path)
        if original:
            token, download = original.groups()
            if not download:
                return self.reply(s.original_export.status(token))
            archive, filename, length = s.original_export.begin_download(token)
            success = False
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/zip" if filename.endswith(".zip") else "application/json")
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Content-Length", str(length))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                shutil.copyfileobj(archive, self.wfile)
                success = True
            finally:
                s.original_export.end_download(success)
            return
        if path.startswith("/api/camera/"):
            name = path.rsplit("/", 1)[-1]
            with s.run.lock:
                image = s.run.images.get(name) if hasattr(s.run, "images") else None
            if image is None:
                return self.reply({"error": "相机不可用。"}, status=404)
            return self.reply(image, "image/jpeg")
        if path == "/api/lerobot/status":
            with s.disk:
                return self.reply(s.exports.status())
        if path == "/api/vr/status":
            return self.reply(s.vr.status())
        if path=="/api/status":
            with s.run.lock:
                snapshot = dict(s.run.snapshot)
            return self.reply(snapshot)
        if path == "/api/preview":
            with s.run.lock:
                state = s.run.snapshot
                preview = {key: state.get(key) for key in (
                    "mode", "sku", "serial", "camera_ready", "camera_error",
                    "cameras", "camera_roles", "camera_errors", "camera_serials",
                )}
                sample = state.get("sample")
                preview["sample"] = {"position": sample["position"]} if sample else None
                preview["arms"] = {role: {"position": arm["position"]}
                                   for role, arm in (state.get("arms") or {}).items() if arm}
            return self.reply(preview)
        if path == "/api/capture_settings":
            return self.reply(s.run.call("capture_settings", {}))
        if path=="/api/info":
            return self.reply({"id":SERVICE_ID,"default":str(s.tasks.default),"key":s.key,
                               "can":s.args.can,"camera":s.args.camera,"sdk_baseline":SDK_TAG,"platform":sys.platform,"lan_demo":s.args.lan_demo})
        if path in ("/api/tasks", "/api/directories"):
            with s.disk:
                return self.reply(s.tasks.list(include_removed=path == "/api/directories"))
        if path=="/api/frame":
            with s.run.lock:
                frame = getattr(s.run,"image",None)
            if not frame:
                raise ValueError("当前没有画面。")
            return self.reply(frame,"image/jpeg")
        # Only registered tasks and finalized episodes expose read endpoints.
        parts = path.strip("/").split("/")
        if len(parts)>=3 and parts[:2]==["api","records"]:
            task=parts[2]
            if len(parts)==3:
                return self.reply(s.tasks.recordings(task))
            folder=s.tasks.episode_dir(task,parts[3])
            if len(parts)==4:
                with (folder/"samples.jsonl").open() as f:
                    return self.reply({"meta":read_json(folder/"episode.json"),"samples":[json.loads(l) for l in f]})
            if (len(parts) in (6, 7) and parts[4]=="frames" and
                    re.fullmatch(r"[0-9]{6,}\.jpg", parts[-1]) and
                    (len(parts) == 6 or re.fullmatch(r"[a-z_]+", parts[5]))):
                return self.reply(folder.joinpath(*parts[4:]).read_bytes(),"image/jpeg")
        if path=="/": path="/index.html"
        asset=(s.project / "web" / path.lstrip("/")).resolve()
        if s.project / "web" not in asset.parents or not asset.is_file():
            return self.reply({"error":"未找到。"},status=404)
        content = asset.read_bytes()
        if asset == s.project / "web" / "index.html":
            # Provide the validated default before the UI modules render their first labels.
            language, revision = saved_language_with_revision(s.project)
            if language:
                attributes = f'data-setup-language="{language}" data-setup-revision="{revision}"'
                content = content.replace(b'data-setup-language=""', attributes.encode(), 1)
        return self.reply(content, mimetypes.guess_type(asset.name)[0] or "application/octet-stream")

    def post(self, path, data):
        s=self.server
        if s.args.lan_demo and path in {
            "/api/choose", "/api/open", "/api/lerobot/open", "/api/vr/start", "/api/vr/stop",
        }:
            return self.reply({"error": "免登录演示模式无法操作宿主机设备或文件管理器。"}, status=403)

        if path == "/api/lerobot/export":
            with s.disk:
                task = data["task"]
                ids = data.get("ids")
                if ids is None:
                    ids = [episode["id"] for episode in s.tasks.recordings(task)]
                if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
                    raise ValueError("请选择已保存的录制。")
                if len(set(ids)) != len(ids):
                    raise ValueError("录制不能重复选择。")
                episodes = [s.tasks.episode_dir(task, i) for i in sorted(ids)]
                return self.reply(s.exports.start(s.tasks.path(task), episodes, data.get("fps", 20)))
        if path == "/api/original-export":
            ids = data.get("ids")
            if not isinstance(ids, list) or not ids or not all(isinstance(item, str) for item in ids) or len(ids) != len(set(ids)):
                raise ValueError("请选择已保存的录制。")
            with s.disk:
                task = data["task"]
                episodes = [s.tasks.episode_dir(task, episode) for episode in ids]
                job = s.original_export.start(task, s.tasks.path(task), episodes)
            return self.reply(job)
        if path == "/api/lerobot/open":
            with s.disk:
                return self.reply(s.exports.open(s.tasks.path(data["task"]), data["id"]))
        if path == "/api/vr/start":
            s.vr.start()
            return self.reply(s.vr.status())
        if path == "/api/vr/stop":
            s.vr.stop()
            return self.reply(s.vr.status())
        if path == "/api/marker_note":
            with s.disk:
                marker = s.tasks.edit_marker_note(data["task"], data["episode"], data["marker"],
                                                  data["note"], data["previous"])
            return self.reply({"marker": marker})
        if path=="/api/clear_directory":
            with s.disk:
                if s.exports.busy():
                    raise ValueError("请等待导出结束再清理录制。")
                if s.original_export.protects(task=data["task"]):
                    raise ValueError("请等待原始录制打包结束后再删除所选录制。")
                s.tasks.clear_directory(data["task"])
            return self.reply({})
        if path=="/api/create":
            with s.disk:
                result=s.run.call("create", data)
            return self.reply(result)
        if path=="/api/choose":
            return self.reply({"path":choose_folder(data.get("language"))})
        if path=="/api/open":
            folder=s.tasks.path(data["task"])
            result=subprocess.run(["open" if sys.platform=="darwin" else "xdg-open",str(folder)],capture_output=True)
            if result.returncode: raise ValueError("无法打开文件管理器，请使用页面上显示的路径。")
            return self.reply({})
        if path in ("/api/export","/api/delete"):
            with s.disk:
                ids=data["ids"]
                if not isinstance(ids,list) or not ids or len(ids)!=len(set(ids)):
                    raise ValueError("请选择已保存的录制。")
                folders=[s.tasks.episode_dir(data["task"],ep) for ep in ids]
                if path=="/api/delete":
                    if s.exports.busy():
                        raise ValueError("请等待导出结束再删除录制。")
                    if s.original_export.protects(episodes=folders):
                        raise ValueError("请等待原始录制打包结束后再删除所选录制。")
                    with s.run.lock:
                        if s.run.snapshot.get("recording"):
                            raise ValueError("请先结束当前录制，再清理本地数据。")
                    for folder in folders:
                        shutil.rmtree(folder)
                    return self.reply({})
                if data.get("original") is True:
                    metadata = [read_json(folder / "episode.json") for folder in folders]
                    if all(item["source"] == "demo" for item in metadata):
                        episodes = []
                        for folder, item in zip(folders, metadata):
                            with (folder / "samples.jsonl").open(encoding="utf-8") as source:
                                samples = []
                                for line in source:
                                    row = json.loads(line)
                                    if not row.get("frame"):
                                        samples.append(row)
                            episodes.append({"meta": item, "samples": samples})
                        return self.reply({"task": read_json(s.tasks.path(data["task"]) / "task.json"),
                                           "episodes": episodes})
                with tempfile.TemporaryFile() as archive:
                    with zipfile.ZipFile(archive,"w",zipfile.ZIP_STORED) as z:
                        z.write(s.tasks.path(data['task'])/"task.json","task.json")
                        for folder in folders:
                            for file in folder.rglob("*"):
                                if file.is_file() and not file.is_symlink():
                                    z.write(file,str(file.relative_to(folder.parent)))
                    length=archive.tell()
                    archive.seek(0)
                    self.send_response(200)
                    self.send_header("Content-Type","application/zip")
                    self.send_header("Content-Disposition",f'attachment; filename="{ORIGINAL_ZIP}"')
                    self.send_header("Content-Length",str(length))
                    self.end_headers()
                    shutil.copyfileobj(archive,self.wfile)
                return
        if path.startswith("/api/"):
            return self.reply(s.run.call(path[5:],data) or {})
        return self.reply({"error":"未找到。"},status=404)

    def log_message(self, fmt,*args):
        if args and str(args[1])[:1] in ("4","5"):
            super().log_message(fmt,*args)


def choose_folder(language=None):
    prompt = "Choose where to save task data" if language == "en" else "选择数采任务的保存位置"
    if sys.platform=="darwin":
        cmd=["osascript","-e",f'POSIX path of (choose folder with prompt "{prompt}")']
    elif shutil.which("zenity"):
        cmd=["zenity","--file-selection","--directory","--title="+prompt]
    else:
        raise ValueError("当前环境没有图形目录选择器，请直接填写绝对路径。")
    result=subprocess.run(cmd,capture_output=True,text=True)
    return result.stdout.strip() if result.returncode==0 else ""
