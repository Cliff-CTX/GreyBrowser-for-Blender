"""A per-user favorites file for the asset IDs GreyBrowser shares across hosts."""

from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3

STORE_ERRORS = (OSError, sqlite3.Error)


class FavoriteStore:
    def __init__(self, path=None):
        root = Path(os.environ["LOCALAPPDATA"]) / "cache" if os.environ.get("LOCALAPPDATA") else Path.home() / ".cache"
        self.path = Path(path) if path is not None else root / "GreyBrowser" / "favorites.sqlite3"
        self._states = {}
        self._stamp = None

    def read(self):
        """Return a cached snapshot, including removals that supersede older local favorites."""
        try:
            stat = self.path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
            if stamp != self._stamp:
                uri = self.path.resolve().as_uri() + "?mode=ro"
                with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as connection:
                    self._states = dict(connection.execute("SELECT key, starred FROM favorites"))
                self._stamp = stamp
        except FileNotFoundError:
            if self._stamp is not None:
                self._states, self._stamp = {}, None
        except STORE_ERRORS:
            pass
        return self._states

    @contextmanager
    def _write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=2)) as connection, connection:
            connection.execute("CREATE TABLE IF NOT EXISTS favorites (key TEXT PRIMARY KEY, starred INTEGER NOT NULL)")
            yield connection
        self._stamp = None

    def seed(self, keys):
        missing = set(keys) - self.read().keys()
        if missing:
            with self._write() as connection:
                connection.executemany("INSERT OR IGNORE INTO favorites VALUES (?, 1)", ((key,) for key in missing))

    def toggle(self, key, *, was_starred=False):
        with self._write() as connection:
            connection.execute("INSERT INTO favorites VALUES (?, ?) ON CONFLICT(key) "
                               "DO UPDATE SET starred = 1 - starred", (key, int(not was_starred)))
            return bool(connection.execute("SELECT starred FROM favorites WHERE key = ?", (key,)).fetchone()[0])
