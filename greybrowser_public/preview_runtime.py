"""Resolve preview sources and publish file revisions to browser views."""

from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

import bpy
import bpy.utils.previews

from . import jobs, local_sources, polyhaven, thumbnail


THUMBNAIL_SOURCES = {"QUIXEL", "PBR", "POLYHAVEN"}
DEFAULT_BATCH_SOURCES = ("PBR", "POLYHAVEN", "QUIXEL")
MISSING_PREVIEW_TTL = 1.0


def batch_sources(scope, enabled):
    if scope == "ALL":
        return tuple(source for source in DEFAULT_BATCH_SOURCES if source in enabled)
    if scope in {"POLY_MATERIALS", "POLY_HDRIS"}:
        return ("POLYHAVEN",)
    return (scope,) if scope in THUMBNAIL_SOURCES else ()


def worker_error(error):
    if isinstance(error, subprocess.TimeoutExpired):
        return f"Thumbnail worker timed out after {error.timeout:g}s"
    if isinstance(error, subprocess.CalledProcessError):
        return f"Thumbnail worker exited with code {error.returncode}"
    return f"Thumbnail worker failed: {error}"


@dataclass(frozen=True)
class PreviewFile:
    path: Path
    stamp: tuple
    revision: int


def run_thumbnail_batch(binary, items, cancelled=None):
    with TemporaryDirectory(prefix="greybrowser-thumbnails-") as temporary:
        request = Path(temporary) / "batch.json"
        request.write_text(json.dumps(list(items), default=str, ensure_ascii=False), encoding="utf-8")
        result = Path(temporary) / "result.json"
        command = [binary, "--background", "--factory-startup", "--offline-mode",
                   "--threads", "1", "--python-exit-code", "1",
                   "--python", str(Path(__file__).with_name("preview_worker.py")), "--", str(request), str(result)]
        flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
        if cancelled is None:
            subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=flags, timeout=60, check=True)
        else:
            with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  creationflags=flags) as process:
                try:
                    deadline = monotonic() + 60
                    while process.poll() is None:
                        if cancelled.wait(.15):
                            result.with_suffix(".cancel").touch()
                            process.wait(timeout=10)
                            break
                        if monotonic() >= deadline:
                            raise subprocess.TimeoutExpired(command, 60)
                finally:
                    if process.poll() is None:
                        process.kill()
                if process.returncode:
                    raise subprocess.CalledProcessError(process.returncode, command)
        rows = json.loads(result.read_text(encoding='utf-8'))
        if (not isinstance(rows, list) or
                any(not isinstance(row, list) or len(row) != 2 or not all(isinstance(v, str) for v in row)
                    for row in rows) or
                (len(rows) != len(items) and not (cancelled and cancelled.is_set()))):
            raise ValueError("Incomplete thumbnail results")
        return rows


class PreviewRuntime:
    def __init__(self, background, changed):
        self.background = background
        self.changed = changed
        self.icons = bpy.utils.previews.new()
        self.icon_revisions = OrderedDict()
        self.files = OrderedDict()
        self.paths = OrderedDict()
        self.misses = OrderedDict()
        self.revision = 0
        self.downloads = {}
        self.failed_downloads = set()
        self.local_queue = OrderedDict()
        self.failed_local = set()
        self.last_error = ""
        self.retry_revision = 0
        self.local_batch = None
        self.retry_local_batch = False
        self.manual_batch = None
        self.manual_waiting = False
        self.idle_after = 0.

    @staticmethod
    def _remember(table, key, item, limit):
        table[key] = item
        table.move_to_end(key)
        if len(table) > limit:
            table.popitem(last=False)
        return item

    def reference(self, path, *, offline=False):
        path = Path(path)
        cached = self.files.get(path)
        try:
            info = path.stat()
        except OSError:
            return cached if offline else None
        stamp = (info.st_mtime_ns, info.st_size)
        if cached is None or cached.stamp != stamp:
            self.revision += 1
            cached = PreviewFile(path, stamp, self.revision)
        return self._remember(self.files, path, cached, 1024)

    def icon(self, file):
        if not file:
            return None
        name = str(file.path)
        try:
            if self.icon_revisions.get(name) != file.revision and name in self.icons:
                del self.icons[name]
            if name not in self.icons:
                self.icons.load(name, name, "IMAGE")
            self.icon_revisions[name] = file.revision
            self.icon_revisions.move_to_end(name)
            if len(self.icon_revisions) > 256:
                oldest, _ = self.icon_revisions.popitem(last=False)
                if oldest in self.icons:
                    del self.icons[oldest]
            return self.icons[name]
        except (OSError, RuntimeError):
            return None

    def invalidate_icon(self, file):
        name = str(file.path)
        if self.icon_revisions.get(name) == file.revision:
            # Keep the icon in the eviction queue until it is reloaded or evicted.
            self.icon_revisions[name] = None

    def invalidate_paths(self):
        self.paths.clear()
        self.misses.clear()

    def publish(self, paths=()):
        for path in paths:
            if path:
                self.files.pop(Path(path), None)
        self.invalidate_paths()
        self.changed()

    def resolve(self, asset, catalog, *, style, poly_cache, allow_poly, fetch=True, grid=False):
        key = (catalog.root, asset["_key"], style, allow_poly, bpy.app.online_access, grid)
        # A read-only sample must not prevent a later interactive request from queuing a better preview.
        if fetch and key in self.paths:
            self.paths.move_to_end(key)
            return self.paths[key]
        if fetch and monotonic() < self.misses.get(key, 0):
            return None
        file = self._resolve(asset, catalog, style, poly_cache, allow_poly, fetch, grid)
        if fetch:
            if file:
                self.misses.pop(key, None)
                self._remember(self.paths, key, file, 512)
            else:
                self._remember(self.misses, key, monotonic() + MISSING_PREVIEW_TTL, 512)
        return file

    def _resolve(self, asset, catalog, style, poly_cache, allow_poly, fetch, grid):
        if name := asset["preview"]:
            try:
                path = local_sources.local_path(catalog.root, name)
                if file := self.reference(path, offline=not catalog.reachable):
                    return file
            except OSError:
                pass
            asset = dict(asset, preview="")
        if catalog.source in THUMBNAIL_SOURCES and catalog.cache and not asset.get("remote"):
            path = thumbnail.destination(catalog.cache, asset, style)
            if path:
                existing = self.reference(path)
                if existing:
                    try:
                        if thumbnail.current(catalog.root, asset, path):
                            return existing
                    except OSError:
                        return existing
                fallback = existing
                if fallback is None and (legacy := thumbnail.legacy_destination(catalog.cache, asset, style)):
                    fallback = self.reference(legacy)
                if (fetch and catalog.reachable
                        and (fallback or asset["section"] == "materials")):
                    self.queue_local(path, ("generate", (catalog.root, catalog.cache, asset, style, False)))
                if fallback:
                    return fallback
        if name := asset.get("online_preview_name"):
            path = poly_cache() / "previews" / name
            if file := self.reference(path):
                return file
            if fetch and allow_poly:
                self.request_download("POLYHAVEN", path, polyhaven.preview, asset["online_preview_url"], path)
        return None

    def request_download(self, source, destination, worker, *args):
        key = (source, destination)
        if key in self.downloads or key in self.failed_downloads:
            return
        if sum(kind == source for kind, _ in self.downloads) >= 12:
            return
        self.downloads[key] = self.background.submit(worker, *args, previews=True)
        self.background.watch(self.finish_downloads, .15, persistent=True)

    def finish_downloads(self):
        paths = []
        completed = False
        for key, future in jobs.completed(self.downloads):
            if future.cancelled():
                continue
            completed = True
            try:
                paths.append(future.result())
            except Exception:
                self.failed_downloads.add(key)
        if completed:
            self.publish(paths)
        return .15 if self.downloads else None

    def retry_failures(self, source=None):
        self.retry_revision += 1
        self.last_error = ""
        self.misses.clear()
        self.failed_downloads = {key for key in self.failed_downloads if source and key[0] != source}
        self.failed_local.clear()
        self.retry_local_batch = self.local_batch is not None

    def cancel_downloads(self, source):
        for (kind, _), future in self.downloads.items():
            if kind == source:
                future.cancel()

    def queue_local(self, path, job):
        if path in self.failed_local or (self.local_pending(path) and path not in self.local_queue):
            return
        self.local_queue.pop(path, None)
        if len(self.local_queue) >= 48:
            self.local_queue.popitem(last=False)
        self.local_queue[path] = job
        self.background.watch(self.process_local, .15, persistent=True)

    def local_pending(self, path):
        return (path in self.local_queue or bool(self.local_batch and path in self.local_batch[1])
                or bool(self.manual_batch and path in self.manual_batch[1]))

    def can_submit_manual(self):
        self.manual_waiting = True
        return not self.local_batch and not self.manual_batch

    def finish_manual(self):
        self.manual_waiting = False

    def submit_manual(self, requests, cancelled):
        self.manual_waiting = False
        paths = set()
        for _, (root, cache, asset, style, _) in requests:
            path = thumbnail.destination(cache, asset, style)
            self.local_queue.pop(path, None)
            paths.add(path)
        future = self.background.submit(run_thumbnail_batch, bpy.app.binary_path, requests, cancelled, previews=True)
        self.manual_batch = (future, paths)
        self.background.watch(self.process_local, .15, persistent=True)
        return future

    def process_local(self):
        if self.manual_batch:
            future, _ = self.manual_batch
            if not future.done():
                return .15
            self.manual_batch = None
            if not future.cancelled() and future.exception() is None:
                self.publish(path for path, _ in future.result())
        idle = self.idle_after - monotonic()
        if idle > 0 and (self.local_queue or self.local_batch):
            return max(.05, idle)
        if self.local_batch:
            future, expected = self.local_batch
            if not future.done():
                return .15
            self.local_batch = None
            try:
                results = future.result()
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                results = [("", worker_error(error))] * len(expected)
            if not self.retry_local_batch:
                for target, (path, error) in zip(expected, results):
                    if error or (path and Path(path) != target):
                        self.failed_local.add(target)
                        self.last_error = error or "Unexpected thumbnail location"
            self.retry_local_batch = False
            self.publish(path for path, _ in results)
        if not self.local_queue:
            return None
        if self.manual_waiting:
            return .15
        queued = dict(self.local_queue.popitem() for _ in range(min(12, len(self.local_queue))))
        future = self.background.submit(run_thumbnail_batch, bpy.app.binary_path, tuple(queued.values()), previews=True)
        self.local_batch = (future, queued)
        return .15

    def clear_session(self):
        self.idle_after = 0.
        self.local_queue.clear()
        self.finish_manual()

    def close(self):
        self.clear_session()
        for future in self.downloads.values():
            future.cancel()
        for batch in (self.local_batch, self.manual_batch):
            if batch:
                batch[0].cancel()
        bpy.utils.previews.remove(self.icons)
