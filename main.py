import signal
import sys
from pathlib import Path

# Direct execution must not depend on the checkout directory's name.
# Give relative imports a package rooted at this file, including when the
# directory contains spaces, Cyrillic characters, or hyphens.
if not __package__:
    from importlib.util import module_from_spec, spec_from_file_location

    application_dir = Path(__file__).resolve().parent
    package_spec = spec_from_file_location(
        "_measurement_system_app",
        application_dir / "__init__.py",
        submodule_search_locations=[str(application_dir)],
    )
    package = module_from_spec(package_spec)
    sys.modules[package_spec.name] = package
    package_spec.loader.exec_module(package)
    __package__ = package_spec.name

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox, QInputDialog

from .main_menu import MainMenu
from .shared.appearance import configure_font
from .shared.sessions import SessionManager
from .shared.recording import RecordingCoordinator
from .shared.recording_options import RecordingOptionsDialog
from .shared.discovery import DeviceDiscovery
from .shared.registry import DeviceRegistry
from .shared.transport import parse_identity
from .shared.devices import DeviceState
from .shared.driver_setup import ensure_system_drivers
from .lan.service import LanService


def create_multimeter():
    from .multimeter.window import MultimeterWindow
    return MultimeterWindow()


def create_power_supply():
    from .power_supply.window import PowerSupplyWindow
    return PowerSupplyWindow()


def create_dac():
    from .dac.window import DacWindow
    return DacWindow()


def create_internal_dac():
    from .internal_dac.internal import InternalDacWindow
    return InternalDacWindow()


class ApplicationController:
    def __init__(self, app, auto_discovery=True, registry=None):
        self.app = app
        self.menu = MainMenu()
        self.lan = LanService(self.menu, auto_discovery=auto_discovery)
        self.manager = SessionManager({
            "multimeter": self._create_debug_multimeter,
            "power_supply": create_power_supply,
            "converter": create_dac,
            "internal_dac": create_internal_dac,
        }, self.menu)
        self.recording = RecordingCoordinator(self.menu)
        self.recording.changed.connect(self._update_recording_button)
        self.recording.error.connect(
            lambda message: QMessageBox.warning(self.menu, "Запись логов", message))
        self.menu.record_button.clicked.connect(self.toggle_all_recording)
        self.menu.device_requested.connect(self.open_device)
        self.menu.lan_requested.connect(self.show_lan)
        self.lan.show_requested.connect(self.show_lan)
        self.lan.error.connect(self.menu.statusBar().showMessage)
        self.lan.restore_requested.connect(self._restore_lan)
        self.lan.prepare_requested.connect(self._prepare_lan)
        self.lan.static_requested.connect(self._configure_static_lan)
        self.lan.discovery.snapshot.connect(self._apply_lan_snapshot)
        self.lan.discovery.warning.connect(self.menu.statusBar().showMessage)
        self.lan.discovery.finished.connect(self._discovery_stopped)
        self.manager.finalizers.append(self.lan)
        self.manager.finalizers.append(self.recording)
        self.menu.exit_requested.connect(self.shutdown)
        self.manager.shutdown_finished.connect(self.finish_shutdown)
        self.manager.shutdown_failed.connect(self.shutdown_failed)
        self.registry = registry if registry is not None else DeviceRegistry(parent=self.menu)
        self.registry.changed.connect(self.menu.update_device)
        self.registry.removed.connect(self.menu.remove_device)
        self.registry.disappeared.connect(self.device_unavailable)
        self._windows = {}
        self._shutting_down = False
        self._auto_discovery = auto_discovery
        self._restore_pending = False
        self._network_action = None
        self.restore_timer = QTimer(self.menu)
        self.restore_timer.setInterval(100)
        self.restore_timer.timeout.connect(self._advance_restore)
        self.discovery = DeviceDiscovery(self.menu)
        self.discovery.snapshot.connect(self._apply_snapshot)
        self.discovery.warning.connect(self.menu.statusBar().showMessage)
        self.discovery.finished.connect(self._discovery_stopped)
        for device in self.registry.devices.values():
            self.menu.update_device(device)
            if device.kind and device.resource:
                if device.interface == "LAN":
                    self.lan.remember(device.resource.split("::")[1])
                else:
                    self.discovery.remember(device.resource, device.baud_rate)
        if auto_discovery:
            self.discovery.start()
            self.lan._update_targets()

    def _create_debug_multimeter(self):
        window = create_multimeter()
        window.set_lan_service(self.lan)
        window.state_changed.connect(lambda *_: self._sync_lan_owned())
        return window

    def _update_recording_button(self):
        button = self.menu.record_button
        button.setText(
            "Остановить общую запись" if self.recording.active
            else "Запись логов со всех устройств"
        )
        if self.recording.active:
            button.setToolTip(f"Папка сеанса: {self.recording.path}")
            self.menu.statusBar().showMessage(
                f"Общая запись · {self.recording.interval_ms / 1000:g} с · {self.recording.path}"
            )
        else:
            button.setToolTip("Выбрать папку и начать общий сеанс записи подключённых приборов")
            if self.recording.path is not None:
                self.menu.statusBar().showMessage(
                    f"Общая запись завершена. Файлы: {self.recording.path}"
                )

    def toggle_all_recording(self):
        if self._shutting_down:
            return
        if self.recording.active:
            errors = self.recording.stop()
            if errors:
                QMessageBox.warning(self.menu, "Общая запись", "\n".join(errors))
            return

        # Capture before the modal folder dialog; later connections join only
        # the next session. Hidden windows remain owned by their sessions.
        windows = self.recording.eligible(
            session.window for session in tuple(self.manager.sessions.values())
        )
        if not windows:
            QMessageBox.information(
                self.menu, "Общая запись",
                "Сначала подключите приборы через их окна. Обнаружения карточки недостаточно.",
            )
            return
        interval_ms = RecordingOptionsDialog.choose(
            self.menu, count=len(windows), interval_ms=self.recording.interval_ms)
        if interval_ms is None:
            return
        directory = QFileDialog.getExistingDirectory(self.menu, "Папка для сеансов записи")
        if not directory:
            return
        try:
            result = self.recording.start(windows, directory, interval_ms=interval_ms)
        except Exception as error:
            QMessageBox.warning(self.menu, "Общая запись", str(error))
            return
        messages = []
        if result.replaced:
            messages.append(
                "Локальная запись остановлена; прежние файлы сохранены:\n"
                + "\n".join(result.replaced)
            )
        if result.errors:
            messages.append("Не удалось запустить запись для части приборов:\n"
                            + "\n".join(result.errors))
        if messages:
            messages.append(f"Папка нового сеанса: {result.path}")
            show = QMessageBox.warning if result.errors else QMessageBox.information
            show(self.menu, "Общая запись", "\n\n".join(messages))

    def show_lan(self):
        if self._shutting_down:
            return
        if self.lan.window is None:
            from .lan.window import LanWindow
            self.lan.window = LanWindow(self.lan)
            self.lan.refresh_adapters()
        self.lan.window.showNormal()
        self.lan.window.raise_()
        self.lan.window.activateWindow()

    def _restore_lan(self):
        self._queue_network_change(self.lan.restore_network)

    def _prepare_lan(self, guid, configuration):
        self._queue_network_change(lambda: self.lan.prepare_network(guid, configuration))

    def _configure_static_lan(self, guid, configuration):
        self._queue_network_change(
            lambda: self.lan.prepare_static_network(guid, configuration))

    def _queue_network_change(self, action):
        self._restore_pending = True
        self._network_action = action
        self.lan.discovery.stop()
        for session in self.manager.sessions.values():
            window = session.window
            if (window is not None and hasattr(window, "radio_lan")
                    and window.radio_lan.isChecked()):
                window.device_unavailable()
        self.restore_timer.start()
        self._advance_restore()

    def _advance_restore(self):
        if self._shutting_down:
            self.restore_timer.stop()
            self._restore_pending = False
            return
        windows = [s.window for s in self.manager.sessions.values()
                   if s.window is not None and hasattr(s.window, "radio_lan")
                   and s.window.radio_lan.isChecked()]
        if self.lan.operation is not None or self.lan.discovery.isRunning() or any(
            window.operation is not None or window.is_connected for window in windows
        ):
            return
        self.restore_timer.stop()
        self._restore_pending = False
        action, self._network_action = self._network_action, None
        action()

    def _sync_lan_owned(self):
        self.lan.discovery.set_owned({
            window.get_resource_name(): window.identity
            for session in self.manager.sessions.values()
            if (window := session.window) is not None
            and getattr(window, "is_connected", False)
            and hasattr(window, "radio_lan")
            and window.radio_lan.isChecked()
        })

    def open_device(self, key):
        try:
            if key not in self.registry.devices:
                self.manager.open_device(key)
                return
            device = self.registry.devices[key]
            if not device.present or device.reachable is False:
                QMessageBox.information(
                    self.menu, "Подключение", "Устройство не подключено"
                )
                return
            kind = device.kind
            if not kind:
                choice, accepted = QInputDialog.getItem(
                    self.menu, "Тип устройства",
                    f"{device.name}\nВыберите интерфейс прибора:",
                    ["Мультиметр", "Источник питания"], 0, False,
                )
                if not accepted:
                    return
                kind = "multimeter" if choice == "Мультиметр" else "power_supply"
            session_key = f"{key}:{kind}"
            self.manager.register(
                session_key, lambda: self._create_window(key, kind)
            )
            window = self.manager.open_device(session_key)
            # A retained USB card can acquire a different VISA address after replug.
            if window is not None and not getattr(
                    window, "is_connected", getattr(window, "_connected", False)):
                window.bound_device = device
                if kind == "power_supply":
                    window.refresh_ports()
                else:
                    window.refresh_bound_device()
        except Exception as exc:
            QMessageBox.critical(self.menu, "Не удалось открыть прибор", str(exc))

    def _apply_snapshot(self, entries):
        if not self._shutting_down:
            self.registry.apply_snapshot(entries, interfaces={"USB", "RS"})

    def _apply_lan_snapshot(self, entries):
        if (not self._shutting_down and not self._restore_pending
                and not self.lan.network_pending and not self.lan.restoring):
            # A queued scan may predate a successful connection. The session's
            # own polling/health check is authoritative while it owns the port.
            entries = {entry["resource"]: entry for entry in entries}
            for session in self.manager.sessions.values():
                window = session.window
                if (window is not None and getattr(window, "is_connected", False)
                        and hasattr(window, "radio_lan")
                        and window.radio_lan.isChecked()):
                    resource = window.get_resource_name()
                    entries[resource] = {
                        "resource": resource, "interface": "LAN",
                        "identity": window.identity, "reachable": True,
                    }
            self.registry.apply_snapshot(entries.values(), interfaces={"LAN"})

    def _create_window(self, key, kind):
        device = self.registry.devices[key]
        if kind == "multimeter":
            from .multimeter.window import MultimeterWindow
            window = MultimeterWindow(device)
            window.set_lan_service(self.lan)
        else:
            from .power_supply.window import PowerSupplyWindow
            window = PowerSupplyWindow(device)
        window.state_changed.connect(
            lambda connected, identity, active, channels:
            self._device_state(window._registry_key, window,
                               connected, identity, active, channels)
        )
        window._registry_key = key
        window.identity_validator = (
            lambda identity: self._validate_identity(window._registry_key, identity)
        )
        window.connection_lost.connect(
            lambda: self._connection_lost(window._registry_key)
        )
        self._windows.setdefault(key, []).append(window)
        return window

    def _validate_identity(self, key, identity):
        kind, serial = parse_identity(identity)
        if serial and any(
            device.key != key and device.kind == kind
            and device.serial_number == serial
            and device.state != DeviceState.DISCONNECTED
            for device in self.registry.devices.values()
        ):
            raise ValueError("Этот прибор уже подключён через другое окно.")

    def _device_state(self, key, window, connected, identity, active, channels):
        if key not in self.registry.devices:
            return
        if connected and not self.registry.devices[key].present:
            window.device_unavailable()
            return
        if not connected and any(
            other is not window and getattr(
                other, "is_connected", getattr(other, "_connected", False)
            ) for other in self._windows.get(key, [])
        ):
            return
        if connected:
            self.registry.devices[key].baud_rate = int(window.baud_combo.currentText())
        try:
            device = self.registry.connection(key, connected, identity, active, channels)
        except ValueError as exc:
            if hasattr(window, "disconnect_instrument"):
                window.disconnect_instrument()
            else:
                window.sig_close.emit()
            window.statusBar().showMessage(str(exc))
            return
        if device.key != key:
            kind = device.kind
            source = self.manager.sessions.pop(f"{key}:{kind}", None)
            previous = self.manager.sessions.get(f"{device.key}:{kind}")
            if previous is not None and previous is not source:
                self.manager.sessions[f"retired:{id(previous)}"] = previous
            if source is not None:
                source.factory = lambda key=device.key, kind=kind: self._create_window(key, kind)
                self.manager.sessions[f"{device.key}:{kind}"] = source
            self._windows.get(key, []).remove(window)
            self._windows.setdefault(device.key, []).append(window)
            window._registry_key = device.key
            window.bound_device = device
        window.setWindowTitle(device.name)
        if connected:
            if device.interface == "LAN":
                self.lan.remember(device.resource.split("::")[1])
            else:
                baud = int(window.baud_combo.currentText())
                self.discovery.remember(device.resource, baud)
        self._sync_lan_owned()

    def _connection_lost(self, key):
        if key not in self.registry.devices:
            return
        device = self.registry.devices[key]
        device.reachable = False
        self.registry.changed.emit(device)

    def device_unavailable(self, key):
        for window in self._windows.get(key, []):
            window.device_unavailable()

    def shutdown(self):
        if self._shutting_down:
            return
        self._shutting_down = True
        self.recording.stop()
        self.restore_timer.stop()
        self.menu.setEnabled(False)
        self.menu.statusBar().showMessage("Завершение работы приборов…")
        self.discovery.stop()
        self.lan.begin_shutdown()
        self._discovery_stopped()

    def _discovery_stopped(self):
        if (self._shutting_down and not self.discovery.isRunning()
                and not self.lan.discovery.isRunning()):
            if self.discovery.manager is not None:
                self.manager.extra_managers.append(self.discovery.manager)
                self.discovery.manager = None
            if self.lan.discovery.manager is not None:
                self.manager.extra_managers.append(self.lan.discovery.manager)
                self.lan.discovery.manager = None
            self.manager.shutdown()

    def finish_shutdown(self):
        self.menu.exit_allowed = True
        self.menu.close()
        self.app.quit()

    def shutdown_failed(self, message):
        self._shutting_down = False
        self.lan.cancel_shutdown()
        self.menu.setEnabled(True)
        if self._auto_discovery and not self.discovery.isRunning():
            self.discovery.resume()
        self.menu.statusBar().showMessage("Завершение отменено. Повторите после восстановления Ethernet.")
        QMessageBox.warning(self.menu, "Завершение приложения", message)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Measurement System")
    configure_font(app)
    app.setQuitOnLastWindowClosed(False)
    if not ensure_system_drivers():
        return 1
    controller = ApplicationController(app)
    signal.signal(signal.SIGINT, lambda *_: controller.menu.close())
    timer = QTimer()
    timer.timeout.connect(lambda: None)
    timer.start(200)
    controller.menu.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
