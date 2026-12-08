"""Own GreyBrowser's worker pools and main-thread callbacks."""

from concurrent.futures import ThreadPoolExecutor

import bpy


def completed(pending):
    """Consume completed futures while allowing callbacks to enqueue fresh work."""
    for key, future in list(pending.items()):
        if future.done():
            del pending[key]
            yield key, future


class BackgroundJobs:
    def __init__(self):
        self.workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="GreyBrowser")
        self.previews = ThreadPoolExecutor(max_workers=3, thread_name_prefix="GreyBrowser Poly Haven")
        self.timers = {}
        self.running = set()
        self.closed = False

    def submit(self, function, *args, previews=False):
        pool = self.previews if previews else self.workers
        return pool.submit(function, *args)

    def watch(self, callback, interval, *, persistent=False):
        existing = self.timers.get(callback)
        if self.closed or (existing and bpy.app.timers.is_registered(existing)):
            return

        def tick():
            if self.closed:
                return None
            self.running.add(tick)
            delay = None
            try:
                delay = callback()
                return delay if self.timers.get(callback) is tick else None
            finally:
                self.running.discard(tick)
                if delay is None and self.timers.get(callback) is tick:
                    self.timers.pop(callback, None)

        self.timers[callback] = tick
        bpy.app.timers.register(tick, first_interval=interval, persistent=persistent)

    def stop_watching(self, callback):
        timer = self.timers.pop(callback, None)
        if timer and timer not in self.running and bpy.app.timers.is_registered(timer):
            bpy.app.timers.unregister(timer)

    def forget_reset_timers(self):
        for callback, timer in tuple(self.timers.items()):
            if timer not in self.running and not bpy.app.timers.is_registered(timer):
                del self.timers[callback]

    def close(self):
        self.closed = True
        for callback in tuple(self.timers):
            self.stop_watching(callback)
        self.previews.shutdown(wait=False, cancel_futures=True)
        self.workers.shutdown(wait=False, cancel_futures=True)
