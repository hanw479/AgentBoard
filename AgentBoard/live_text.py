"""Small in-memory SSE snapshots, scoped to a single conversation."""
import threading


class LiveText:
    def __init__(self):
        self.changed = threading.Condition()
        self.current = {}

    def publish(self, key, event):
        with self.changed:
            if event == self.current.get(key):
                return
            if event is None:
                self.current.pop(key, None)
            else:
                self.current[key] = event
            self.changed.notify_all()

    def listen(self, key):
        previous = object()
        while True:
            with self.changed:
                updated = self.changed.wait_for(
                    lambda: self.current.get(key) != previous, timeout=8)
                previous = self.current.get(key)
            if updated:
                yield previous or {"text": None}
            else:
                yield None
