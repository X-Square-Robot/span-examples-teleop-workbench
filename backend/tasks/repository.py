"""Portable task folders, local task index, and completed Episode lookup."""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import stat
import unicodedata
import uuid

from backend.metadata import atomic_json, marker_note, now, read_json


def clean_description(description):
    if not isinstance(description, str) or len(description.strip()) > 200:
        raise ValueError("任务描述最多可填写 200 个字符。")
    return description.strip()


class Tasks:
    def __init__(self, project, state_dir=None):
        self.default = project / "data"
        self.default.mkdir(exist_ok=True)
        self.local = state_dir or project / ".local"
        self.local.mkdir(parents=True, exist_ok=True)
        self.index = self.local / "tasks.json"
        self.entries = read_json(self.index) if self.index.exists() else {}
        for task_id, entry in self.entries.items():
            if isinstance(entry, str):
                # Early indexes contained only the task directory.
                try:
                    name = read_json(Path(entry) / "task.json")["name"]
                except (OSError, ValueError, KeyError):
                    name = re.sub(r"^\d{8}_\d{6}_", "", Path(entry).name)
                self.entries[task_id] = {"path": entry, "name": name}
        self.removed_index = self.local / "removed-tasks.json"
        self.removed = set(read_json(self.removed_index)) if self.removed_index.exists() else set()

    def create(self, name, root, description="", sku="single"):
        name = str(name).strip()
        if not name or len(name) > 80 or re.search(r'[\x00-\x1f/\\]', name):
            raise ValueError("任务名须为 1–80 个字符，且不能包含路径分隔符。")
        description = clean_description(description)
        key = unicodedata.normalize("NFC", name)
        if any(unicodedata.normalize("NFC", item["name"]) == key
               for task_id, item in self.entries.items() if task_id not in self.removed):
            raise ValueError("已有同名任务，请更换任务名称。")
        root = Path(root or self.default).expanduser()
        if not root.is_absolute() or not root.is_dir():
            raise ValueError("请选择已有的本地目录，或填写完整的绝对路径。")
        root = root.resolve()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        stem = f"{stamp}_{name}"
        registered_paths = {entry["path"] for entry in self.entries.values()}
        for suffix in range(10000):
            path = root / (stem if not suffix else f"{stem}_{suffix:02d}")
            if str(path) in registered_paths:
                continue
            try:
                path.mkdir()
                break
            except FileExistsError:
                continue
        else:
            raise ValueError("该目录的同名任务过多，请更换任务名。")
        task_id = uuid.uuid4().hex
        try:
            atomic_json(path / "task.json", {"id": task_id, "name": name, "description": description,
                                            "created": now(), "schema": 1, "sku": sku})
            updated = {**self.entries, task_id: {"path": str(path), "name": name, "sku": sku}}
            atomic_json(self.index, updated)
            self.entries = updated
        except Exception:
            # Only files created by this call are eligible for rollback.
            (path / "task.json").unlink(missing_ok=True)
            try:
                path.rmdir()
            except OSError:
                pass
            raise
        return task_id

    def remove(self, task_id):
        if task_id not in self.entries:
            raise ValueError("找不到这项本地任务。")
        updated = self.removed | {task_id}
        atomic_json(self.removed_index, sorted(updated))
        self.removed = updated

    def path(self, task_id, for_capture=False):
        if task_id not in self.entries:
            raise ValueError("找不到这项本地任务。")
        if for_capture and task_id in self.removed:
            raise ValueError("该任务已删除，可在「本地数据」查看以往录制。")
        path = Path(self.entries[task_id]["path"])
        manifest = path / "task.json"
        if path.is_symlink() or manifest.is_symlink() or not path.is_dir():
            raise ValueError("原任务目录不可用，请检查保存位置。")
        metadata = read_json(manifest)
        if not isinstance(metadata, dict) or metadata.get("id") != task_id:
            raise ValueError("原任务目录不可用，请检查保存位置。")
        return path

    def clear_directory(self, task_id):
        if task_id not in self.entries or task_id not in self.removed:
            raise ValueError("只能清理已删除任务的目录。")
        folder = Path(self.entries[task_id]["path"])
        if folder.parent.resolve() != folder.parent:
            raise ValueError("保存位置已变更，请重新检查目录。")
        if any(folder in Path(entry["path"]).parents and Path(entry["path"]).is_dir()
               for entry in self.entries.values()):
            raise ValueError("该目录内还有其他任务目录，请先单独处理子任务的数据。")

        # Pin the directory and check its manifest before touching any contents.
        # A folder restored or replaced in Finder must never retarget this operation.
        try:
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return
        try:
            flags = os.O_RDONLY | os.O_NOFOLLOW
            with os.fdopen(os.open("task.json", flags, dir_fd=fd), "rb") as manifest:
                contents = manifest.read()
                metadata = json.loads(contents)
                if not isinstance(metadata, dict) or metadata.get("id") != task_id:
                    raise ValueError("目录对应的任务已变更，请重新查看。")
            # Keep the task manifest until the end so a failed cleanup can be retried.
            for location, dirs, files, parent in os.fwalk(".", topdown=False, dir_fd=fd):
                for name in files:
                    if location != "." or name != "task.json":
                        os.unlink(name, dir_fd=parent)
                for name in dirs:
                    if stat.S_ISLNK(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode):
                        os.unlink(name, dir_fd=parent)
                    else:
                        os.rmdir(name, dir_fd=parent)
            if not os.path.samestat(os.fstat(fd), folder.lstat()):
                raise ValueError("目录位置已变更，请重新查看。")
            os.unlink("task.json", dir_fd=fd)
            try:
                os.rmdir(folder)
            except OSError:
                # For instance, Finder may have added a file during the cleanup.
                if os.fstat(fd).st_nlink:
                    try:
                        restore = os.open("task.json", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
                    except FileExistsError:
                        pass
                    else:
                        with os.fdopen(restore, "wb") as manifest:
                            manifest.write(contents)
                raise
        finally:
            os.close(fd)

    def edit(self, data):
        manifest = self.path(data["id"], for_capture=True) / "task.json"
        task = read_json(manifest)
        if data.get("name", task["name"]) != task["name"]:
            raise ValueError("任务名称创建后不可修改。")
        if "previous_description" in data and data["previous_description"] != task.get("description", ""):
            raise ValueError("任务描述已更新，请关闭后重新编辑。")
        task["description"] = clean_description(data["description"])
        atomic_json(manifest, task)

    def list(self, include_removed=False):
        result = []
        for task_id, entry in reversed(list(self.entries.items())):
            location = entry["path"]
            removed = task_id in self.removed
            if removed and not include_removed:
                continue
            try:
                folder = self.path(task_id)
                item = dict(read_json(folder / "task.json"), path=location, available=True)
                if include_removed:
                    item["count"] = sum(1 for p in folder.glob("episode_*") if not p.is_symlink() and (p / "episode.json").is_file())
                    item["directory_revision"] = str(folder.stat().st_mtime_ns)
            except (OSError, ValueError):
                if include_removed:
                    continue
                item = {"id": task_id, "name": entry["name"], "path": location, "available": False}
            item.setdefault("sku", entry.get("sku", "single"))
            item["removed"] = removed
            result.append(item)
        return result

    def episode_dir(self, task, episode):
        if not re.fullmatch(r"episode_[0-9]{4,}", episode or ""):
            raise ValueError("录制编号无效。")
        path = self.path(task) / episode
        if path.is_symlink() or not (path / "episode.json").is_file():
            raise ValueError("找不到这条已保存的录制。")
        return path

    def recordings(self, task):
        result = []
        for path in self.path(task).glob("episode_*"):
            if not path.is_symlink() and (path / "episode.json").is_file():
                result.append(read_json(path / "episode.json"))
        return sorted(result, key=lambda ep: int(ep["id"].split("_")[1]), reverse=True)

    def edit_marker_note(self, task, episode, marker_id, note, previous):
        note = marker_note(note)
        path = self.episode_dir(task, episode) / "episode.json"
        meta = read_json(path)
        for marker in meta.get("markers", []):
            if type(marker_id) is int and marker["id"] == marker_id:
                if marker["note"] != note:
                    if marker["note"] != previous:
                        raise ValueError("标记备注已变更，请重新打开回放后再编辑。")
                    marker["note"] = note
                    atomic_json(path, meta)
                return marker
        raise ValueError("找不到该标记点。")
