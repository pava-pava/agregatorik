"""Publish the pilot menu only while the configured HTTPS tunnel reaches our server."""

import json
from dataclasses import dataclass
from threading import Event, Thread
from urllib import request


@dataclass(frozen=True)
class WebAppLink:
    url: str


class MiniAppMenu:
    def __init__(self, public, local, health, allowed, api):
        self.public, self.local = public, local
        self.health, self.allowed, self.api = health, allowed, api
        self.ready = False
        self.applied = {}
        self.stop_event = Event()
        self.worker = Thread(target=self.watch, daemon=True)

    def check(self, origin):
        url = origin + "/healthz"
        probe = request.Request(url, headers={"Accept": "application/json", "ngrok-skip-browser-warning": "1"})
        with request.urlopen(probe, timeout=4) as response:
            return response.geturl() == url and json.loads(response.read(1024)) == self.health

    def reconcile(self):
        try:
            self.ready = self.check(self.local) and self.check(self.public)
        except (OSError, ValueError):
            self.ready = False
        desired = self.public if self.ready else ""
        for owner in self.allowed:
            if self.applied.get(owner) != desired:
                try:
                    self.api(owner, desired)
                except OSError:
                    continue
                self.applied[owner] = desired

    def watch(self):
        while not self.stop_event.is_set():
            self.reconcile()
            self.stop_event.wait(15)

    def start(self):
        self.worker.start()

    def stop(self):
        self.stop_event.set()
        self.worker.join(timeout=10)
