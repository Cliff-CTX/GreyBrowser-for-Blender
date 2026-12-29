"""Prepare nearby GPU grid images in an isolated background Blender."""

from collections import OrderedDict
from dataclasses import dataclass
import atexit
import json
import os
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic

from .grid_decode_worker import HEADER, MAX_EDGE

BATCH_SIZE = 8
CACHE_SIZE = 32


@dataclass(frozen=True)
class DetailRequest:
    path: Path
    stamp: tuple
    edge: int


class GridDecoder:
    def __init__(self):
        self.directory = None
        self.process = None
        self.pending = ()
        self.ready = OrderedDict()
        self.failed = set()
        self.deadline = 0.0
        self.disabled = False

    def start(self, binary):
        flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
        try:
            self.directory = TemporaryDirectory(prefix="greybrowser-grid-", ignore_cleanup_errors=True)
            root = Path(self.directory.name)
            self.request = root / "request.json"
            self.reply = root / "pixels"
            command = [binary, "--background", "--factory-startup", "--offline-mode", "--threads", "1",
                       "--python-exit-code", "1", "--python", str(Path(__file__).with_name("grid_decode_worker.py")),
                       "--", str(root)]
            self.process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                            creationflags=flags)
        except OSError:
            self.close()
            return False
        atexit.register(self.close)
        return True

    def submit(self, binary, files):
        if self.disabled or self.pending:
            return
        batch = tuple(dict.fromkeys(file for file in files if file not in self.ready and file not in self.failed))
        if self.process is not None and self.process.poll() == 0:
            self.stop()
        if not batch or (self.process is None and not self.start(binary)):
            return
        self.pending = batch[:BATCH_SIZE]
        self.deadline = monotonic() + (30 if isinstance(batch[0], DetailRequest) else 8)
        try:
            draft = self.request.with_suffix(".tmp")
            paths = [[str(f.path), f.edge] if isinstance(f, DetailRequest) else str(f.path) for f in self.pending]
            draft.write_text(json.dumps(paths), encoding="utf-8")
            draft.replace(self.request)
        except OSError:
            self.close()

    def collect(self):
        if not self.pending:
            return False
        try:
            if not self.reply.is_file():
                if self.process.poll() is not None or monotonic() >= self.deadline:
                    self.close()
                return False
            with self.reply.open("rb") as stream:
                for file in self.pending:
                    width, height = HEADER.unpack(stream.read(HEADER.size))
                    if not width or not height:
                        if len(self.failed) < 128:
                            self.failed.add(file)
                        continue
                    if max(width, height) > (file.edge if isinstance(file, DetailRequest) else MAX_EDGE):
                        raise ValueError("Invalid thumbnail dimensions")
                    pixels = stream.read(width*height*4)
                    if len(pixels) != width*height*4:
                        raise ValueError("Incomplete thumbnail data")
                    self.ready[file] = (width, height, pixels)
                    if isinstance(file, DetailRequest) and file.edge > MAX_EDGE:
                        # Rapid arrow navigation can leave discarded large replies in this shared queue.
                        for old in tuple(self.ready):
                            if old != file and isinstance(old, DetailRequest) and old.edge > MAX_EDGE:
                                del self.ready[old]
                    if len(self.ready) > CACHE_SIZE:
                        self.ready.popitem(last=False)
            self.reply.unlink()
            self.pending = ()
            return True
        except (OSError, ValueError, struct.error):
            self.close()
            return False

    def close(self):
        self.disabled = True
        self.pending = ()
        self.ready.clear()
        self.stop()

    def stop(self):
        atexit.unregister(self.close)
        if self.process is not None:
            if self.process.poll() is None:
                try:
                    self.process.kill()
                    self.process.wait(timeout=1)
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    pass
            self.process = None
        if self.directory is not None:
            self.directory.cleanup()
            self.directory = None
