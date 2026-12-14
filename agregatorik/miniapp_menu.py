"""Publish the pilot menu only while the configured HTTPS tunnel reaches our server."""

import json
from dataclasses import dataclass
from threading import Event, Thread
from urllib import request

from .miniapp import https_origin


def health_at(origin):
    url = origin + "/healthz"
    probe = request.Request(url, headers={"Accept": "application/json"})
    with request.urlopen(probe, timeout=4) as response:
        return json.loads(response.read(1024)) if response.geturl() == url else None


@dataclass(frozen=True)
class WebAppLink:
    url: str


class MiniAppMenu:
    def __init__(self, public, local, health, allowed, api, *, url_file=None, set_origin=None):
        self.fixed_url, self.local = public, local
        self.url_file, self.set_origin = url_file, set_origin
        self.public = ""
        self.verified_origin = ""
        self.probe_failures = 0
        self.health, self.allowed, self.api = health, allowed, api
        self.applied = {}
        self.stop_event = Event()
        self.worker = Thread(target=self.watch, daemon=True)

    def check(self, origin):
        return health_at(origin) == self.health

    def reconcile(self):
        desired = ""
        candidate = ""
        try:
            candidate = self.fixed_url
            if not candidate and self.url_file:
                candidate = https_origin(self.url_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            candidate = ""
        if candidate != self.verified_origin:
            self.verified_origin = ""
            self.probe_failures = 0
        if candidate:
            try:
                if self.check(self.local) and self.check(candidate):
                    desired = self.verified_origin = candidate
                    self.probe_failures = 0
                else:
                    self.verified_origin = ""
                    self.probe_failures = 0
            except OSError:
                # Avoid removing the menu for an isolated tunnel timeout.
                self.probe_failures += 1
                if self.verified_origin and self.probe_failures < 3:
                    desired = self.verified_origin
            except ValueError:
                self.verified_origin = ""
        if self.set_origin:
            self.set_origin(self.verified_origin or None)
        self.public = desired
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
