"""Probe explicit IPv4 targets without enumerating a whole subnet."""

import threading
from ipaddress import IPv4Address

import pyvisa
from PyQt6.QtCore import QThread, pyqtSignal

from ..shared.transport import claims, open_meter


def normalize_ip(value):
    address = IPv4Address(value.strip())
    if (address.is_unspecified or address.is_multicast or address.is_loopback
            or str(address) == "255.255.255.255"):
        raise ValueError("Укажите IPv4-адрес мультиметра.")
    return str(address)


def lan_resource(address):
    return f"TCPIP0::{normalize_ip(address)}::INSTR"


class LanDiscovery(QThread):
    snapshot = pyqtSignal(object)
    warning = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.manager = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._targets = set()
        self._owned = {}

    def set_targets(self, addresses):
        addresses = {normalize_ip(address) for address in addresses}
        with self._lock:
            changed = self._targets != addresses
            self._targets = addresses
        if changed:
            self._wake.set()

    def set_owned(self, devices):
        # Only confirmed sessions may stand in for a discovery probe.
        with self._lock:
            self._owned = dict(devices)

    def stop(self):
        self._stop.set()
        self._wake.set()

    def resume(self):
        self._stop.clear()
        self._wake.set()
        self.start()

    def refresh(self):
        self._wake.set()

    def scan(self):
        with self._lock:
            targets, owned = sorted(self._targets), dict(self._owned)
        if not targets:
            return []
        if self.manager is None:
            self.manager = pyvisa.ResourceManager()
        result = []
        for address in targets:
            if self._stop.is_set():
                break
            resource = lan_resource(address)
            entry = {"resource": resource, "interface": "LAN",
                     "identity": "", "reachable": False}
            with claims.temporary(resource) as acquired:
                if not acquired:
                    # A connection/measurement owns this resource. Never open a
                    # second VISA session just to check an active instrument.
                    entry["identity"] = owned.get(resource, "")
                    entry.pop("reachable")
                else:
                    instrument = None
                    try:
                        instrument, identity = open_meter(self.manager, resource)
                        entry.update(identity=identity, reachable=True)
                    except Exception as exc:
                        entry["detail"] = str(exc)
                    finally:
                        if instrument is not None:
                            try:
                                instrument.close()
                            except Exception:
                                pass
            result.append(entry)
        return result

    def run(self):
        while not self._stop.is_set():
            self._wake.clear()
            try:
                entries = self.scan()
                if not self._stop.is_set():
                    self.snapshot.emit(entries)
            except Exception as exc:
                # A backend failure does not prove that every meter vanished.
                self.warning.emit(f"Поиск LAN: {exc}")
            self._wake.wait(3)
