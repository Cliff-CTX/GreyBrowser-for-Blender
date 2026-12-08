"""Own local catalog snapshots, scan scheduling, and refresh state."""

from dataclasses import dataclass
import json
from threading import Event

from . import asset_records, library, library_refresh, local_sources


def catalog_cache(base, source, path, mode, excluded):
    base = base / source.lower()
    if mode == "AUTO" and not excluded:
        return library.cache_folder(base, path)
    config = json.dumps([str(path), mode, [str(child) for child in excluded]])
    return library.cache_folder(base, config)


def merge_downloads(entries, downloads):
    if not downloads:
        return entries

    def files(asset):
        return tuple(sorted(asset.get("files", {}).items())), asset.get("image")

    entries = list(entries)
    existing = {files(asset) for asset in entries}
    for asset in downloads:
        key = files(asset)
        if key not in existing:
            entries.append(asset)
            existing.add(key)
    return entries


@dataclass(frozen=True)
class CatalogJob:
    catalog: asset_records.SourceCatalog
    phase: str


class CatalogLifecycle:
    def __init__(self, submit=None):
        self.submit = submit
        self.catalogs = {}
        self.pending = {}
        self.probes = {}
        self.probe_cancel = Event()

    def configure(self, folders, sources, cache_base, *, refresh=False, source_filter=""):
        slots = {slot for _, slot, _, _, _ in folders}
        changed = False
        for slot, catalog in list(self.catalogs.items()):
            if catalog.source in sources and slot not in slots:
                del self.catalogs[slot]
                changed = True
        for source, slot, root, mode, excluded in folders:
            rescan = refresh and (not source_filter or source == source_filter)
            catalog = self.catalogs.get(slot)
            if catalog is None or (catalog.root, catalog.mode, catalog.excluded) != (root, mode, excluded):
                cache = catalog_cache(cache_base, source, root, mode, excluded) if root else None
                catalog = asset_records.SourceCatalog(source, root, cache, mode=mode, excluded=excluded)
                self.catalogs[slot] = catalog
                changed = True
                if root:
                    self._restore(slot, catalog)
            if rescan:
                self.request_scan(slot)
        return changed

    def _restore(self, slot, catalog):
        key = (slot, catalog.cache)
        if key in self.pending:
            # A folder can be removed and re-added before its previous worker finishes.
            catalog.job = self.pending[key][0]
            return
        self._start(slot, catalog, "restore", asset_records.load_snapshot,
                    catalog.source, catalog.root, catalog.cache, slot)

    def _start(self, slot, catalog, phase, worker, *args):
        catalog.job = self.submit(worker, *args)
        self.pending[(slot, catalog.cache)] = (catalog.job, CatalogJob(catalog, phase))

    def request_scan(self, slot, *, follow_up=False, manual=True):
        catalog = self.catalogs.get(slot)
        if not catalog or not catalog.root:
            return
        if manual:
            catalog.requested_scan = True
        if catalog.job is not None:
            catalog.scan_pending |= manual or follow_up
            return
        self._scan(slot, catalog)

    def _scan(self, slot, catalog):
        key = (slot, catalog.cache)
        if probe := self.probes.pop(key, None):
            probe[0].cancel()
        catalog.scan_pending = False
        catalog.refresh_observed = None
        self._start(slot, catalog, "scan", local_sources.scan, catalog.root, catalog.cache, catalog.source,
                    catalog.mode, catalog.excluded)

    def accept_download(self, slot, root, entries):
        catalog = self.catalogs.get(slot)
        if catalog is None or catalog.root != root:
            return False
        catalog.downloads = merge_downloads(catalog.downloads, entries)
        catalog.entries = merge_downloads(catalog.entries, catalog.downloads)
        catalog.set_availability(True)
        self.request_scan(slot, follow_up=True, manual=False)
        return True

    def complete(self, source_labels):
        completed, changed = set(), set()
        for key, (future, task) in tuple(self.pending.items()):
            if not future.done():
                continue
            del self.pending[key]
            slot, cache = key
            catalog = self.catalogs.get(slot)
            if catalog is None or catalog.cache != cache or catalog.job is not future:
                continue
            catalog.job = None
            if task.catalog is not catalog:
                self._restore(slot, catalog)
                continue
            completed.add(catalog.source)
            before = (catalog.entries, catalog.reachable, catalog.error, catalog.has_index)
            needs_scan = catalog.scan_pending or (task.phase == "restore" and catalog.requested_scan)
            try:
                if task.phase == "restore":
                    ready, loaded = future.result()
                    catalog.entries = merge_downloads(loaded.entries, catalog.downloads)
                    catalog.has_index = loaded.has_index
                    catalog.set_availability(loaded.reachable)
                    needs_scan |= not ready and loaded.reachable
                else:
                    rows = asset_records.attach_source(catalog.source, future.result(), slot)
                    catalog.entries = merge_downloads(rows, catalog.downloads) if needs_scan else rows
                    if not needs_scan:
                        catalog.downloads.clear()
                    catalog.has_index = True
                    catalog.set_availability(True)
            except OSError:
                catalog.set_availability(False)
            except Exception as error:
                catalog.set_availability(False, f"{source_labels[catalog.source]}: {error}")
            if needs_scan:
                self._scan(slot, catalog)
            else:
                catalog.requested_scan = False
            if before != (catalog.entries, catalog.reachable, catalog.error, catalog.has_index):
                changed.add(catalog.source)
        return completed, changed

    def poll_refresh(self, enabled, now):
        changed = set()
        started = False
        for key, (future, catalog) in tuple(self.probes.items()):
            if not future.done():
                continue
            del self.probes[key]
            if self.catalogs.get(key[0]) is not catalog or catalog.source not in enabled or catalog.job:
                continue
            catalog.refresh_due = now + library_refresh.POLL_SECONDS
            try:
                signature, stale_index, indexed, pause = future.result()
            except (OSError, ValueError):
                if catalog.set_availability(False):
                    changed.add(catalog.source)
                catalog.refresh_observed = None
                continue
            catalog.refresh_due = now + pause
            if catalog.refresh_signature is None and not stale_index and indexed and not catalog.error:
                catalog.refresh_signature = signature
                if catalog.set_availability(True):
                    changed.add(catalog.source)
            elif signature == catalog.refresh_signature and catalog.reachable:
                catalog.refresh_observed = None
            else:
                settled, catalog.refresh_observed = library_refresh.stable_change(
                    signature, catalog.refresh_observed, now)
                if settled:
                    catalog.refresh_signature = signature
                    self._scan(key[0], catalog)
                    started = True
                else:
                    catalog.refresh_due = now + library_refresh.QUIET_SECONDS
        for slot, catalog in self.catalogs.items():
            key = (slot, catalog.cache)
            if (catalog.source in enabled and catalog.root and not catalog.job
                    and key not in self.probes and now >= catalog.refresh_due):
                future = self.submit(library_refresh.probe, catalog.source, catalog.root,
                                     catalog.excluded, catalog.cache, self.probe_cancel)
                self.probes[key] = (future, catalog)
        if self.probes:
            return changed, started, .5
        due = (c.refresh_due for c in self.catalogs.values() if c.source in enabled and c.root and not c.job)
        deadline = now + library_refresh.POLL_SECONDS
        return changed, started, max(.5, min(deadline, min(due, default=deadline))-now)

    def stop_refresh(self):
        self.probe_cancel.set()
        for future, _ in self.probes.values():
            future.cancel()
        self.probes.clear()
        self.probe_cancel = Event()

    def clear(self):
        self.stop_refresh()
        for future, _ in self.pending.values():
            future.cancel()
        self.pending.clear()
        self.catalogs.clear()
