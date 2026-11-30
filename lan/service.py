"""One DHCP server and Ethernet configuration for the entire application."""

from PyQt6.QtCore import QObject, QSettings, QTimer, pyqtSignal

from ..multimeter.lan_workers import OperationWorker, prepare_lan
from ..multimeter.network_utils import LanConfigurator, list_adapters
from .discovery import LanDiscovery, normalize_ip


def create_server(**kwargs):
    from ..multimeter.dhcp_server import MiniDhcpServer
    return MiniDhcpServer(**kwargs)


def stop_server(server):
    server.stop()
    if server.is_alive():
        raise RuntimeError("DHCP ещё не завершился. Повторите остановку перед изменением Ethernet.")


class LanService(QObject):
    changed = pyqtSignal()
    error = pyqtSignal(str)
    restore_requested = pyqtSignal()
    prepare_requested = pyqtSignal(object, object)
    show_requested = pyqtSignal()

    def __init__(self, parent=None, settings=None, configurator=None, auto_discovery=True):
        super().__init__(parent)
        self.settings = settings if settings is not None else QSettings(
            "MyLab", "MeasurementSystem"
        )
        self.configurator = configurator if configurator is not None else LanConfigurator()
        self.discovery = LanDiscovery(self)
        self.discovery.snapshot.connect(self._probe_results)
        self.auto_discovery = auto_discovery
        self.adapters = []
        self.all_adapters = []
        self.plan = None
        self.server = None
        self.leases = {}
        self._lease_targets = set()
        self._known_targets = set()
        self.manual_targets = set()
        for address in self.settings.value("lan/manual_ips", [], type=list):
            try:
                self.manual_targets.add(normalize_ip(address))
            except ValueError:
                pass
        self.operation = None
        self.status = "Выберите Ethernet для DHCP или добавьте известный IP вручную."
        self.shutting_down = False
        self.shutdown_complete = False
        self._shutdown_error = None
        self._shutdown_network_done = False
        self.window = None
        self.network_pending = False
        self.restoring = False
        self.probes = {}
        self._manual_check = None
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.check_server)

    def _run(self, operation, succeeded, status):
        if self.operation is not None:
            return False
        self.status = status
        self.operation = OperationWorker(operation, self)
        self.operation.succeeded.connect(succeeded)
        self.operation.failed.connect(self._failed)
        self.operation.finished.connect(self._finished)
        self.changed.emit()
        self.operation.start()
        return True

    def _failed(self, message):
        self.status = message
        if self.shutting_down:
            self._shutdown_error = message
        else:
            self.error.emit(message)

    def _finished(self):
        worker = self.operation
        self.operation = None
        worker.deleteLater()
        self.network_pending = False
        self.restoring = False
        self._update_targets()
        self.changed.emit()

    def refresh_adapters(self):
        if self.plan is None and not self.shutting_down:
            self._run(list_adapters, self._adapters_received, "Поиск Ethernet-адаптеров…")

    def _adapters_received(self, adapters):
        self.all_adapters = adapters
        self.adapters = [adapter for adapter in adapters if adapter["ethernet"]]
        self.status = ("Выберите Ethernet и запустите DHCP."
                       if self.adapters else "Физический Ethernet-адаптер не найден.")
        if self.configurator.has_backup():
            self.status = "Сохранены прежние настройки Ethernet. Сначала восстановите их."

    def remember(self, address):
        self._known_targets.add(normalize_ip(address))
        self._update_targets()

    def add_manual(self, address):
        if self.shutting_down:
            return
        address = normalize_ip(address)
        self.manual_targets.add(address)
        self.settings.setValue("lan/manual_ips", sorted(self.manual_targets))
        self.settings.sync()
        self.status = f"Проверка мультиметра {address}…"
        self._manual_check = address
        self._update_targets()
        self.discovery.refresh()
        self.changed.emit()

    def _probe_results(self, entries):
        for entry in entries:
            address = entry["resource"].split("::")[1]
            if "reachable" not in entry:
                status = "Порт занят окном прибора"
            elif entry["reachable"]:
                status = "Мультиметр найден"
            else:
                status = "Нет ответа мультиметра"
            self.probes[address] = (status, entry.get("detail") or entry.get("identity", ""))
            if address == self._manual_check:
                self.status = f"{address}: {status.lower()}."
                self._manual_check = None
        self.changed.emit()

    def _update_targets(self):
        self.discovery.set_targets(self.manual_targets | self._known_targets | self._lease_targets)
        if (self.auto_discovery and not self.shutting_down and not self.network_pending
                and not self.restoring
                and not self.discovery.isRunning()
                and (self.manual_targets or self._known_targets or self._lease_targets)):
            self.discovery.resume()

    def start(self, guid, configuration):
        if (self.shutting_down or self.network_pending or self.server is not None
                or self.operation is not None):
            return
        if self.plan is not None:
            self._start_server(self.plan)
            self.changed.emit()
        else:
            self.network_pending = True
            self.changed.emit()
            self.prepare_requested.emit(guid, configuration)
        self.settings.setValue("lan/adapter", guid)

    def prepare_network(self, guid, configuration):
        self._run(
            lambda: prepare_lan(self.configurator, guid, configuration),
            self._start_server, "Подготовка Ethernet и запуск DHCP…",
        )

    def _start_server(self, plan):
        self.plan = plan
        if self.shutting_down:
            return
        try:
            self.server = create_server(**{
                "interface": plan["capture_interface"],
                **{key: plan[key] for key in (
                    "pool_start", "pool_end", "gateway", "server_ip"
                )},
                "subnet_mask": plan["mask"],
            })
            self.server.start()
            self.status = "DHCP запускается. На мультиметрах включите DHCP и нажмите Apply."
            self.timer.start()
        except Exception as exc:
            self.server = None
            self.status = f"Не удалось запустить DHCP: {exc}"
            self.error.emit(self.status)

    def check_server(self):
        if self.server is None or self.operation is not None or self.shutting_down:
            return
        if self.server.error or not self.server.is_alive():
            message = self.server.error or "Поток DHCP завершился."
            self.stop(message=f"Ошибка DHCP: {message}. Настройки Ethernet сохранены до восстановления.")
            return
        if self.server.running:
            self.leases = self.server.get_leases()
            # Keep probing issued IPs after lease release/expiry: lease lifetime
            # is not a measure of reachability or instrument connection state.
            self._lease_targets.update(self.leases.values())
            self.status = f"DHCP работает · IP ПК: {self.plan['server_ip']} · клиентов: {len(self.leases)}"
            self._update_targets()
            self.changed.emit()

    def stop(self, message=None):
        if self.operation is not None or self.shutting_down or self.network_pending:
            return
        if self.server is None:
            return
        self.timer.stop()
        server = self.server

        def stopped(_):
            self.server = None
            self.status = message or "DHCP остановлен. IP ПК сохранён до восстановления Ethernet."

        self._run(lambda: stop_server(server), stopped, "Остановка DHCP…")

    def restore(self):
        if self.operation is not None or self.shutting_down or self.network_pending:
            return
        self.network_pending = True
        self.changed.emit()
        self.restore_requested.emit()
        # The controller disconnects LAN sessions first; the restoration itself
        # is requested later when their outstanding I/O has finished.

    def restore_network(self):
        if self.operation is not None:
            return
        self.timer.stop()
        self.restoring = True
        server = self.server

        def restore():
            if server is not None:
                stop_server(server)
            self.configurator.restore()

        def restored(_):
            self.server = None
            self.plan = None
            self.leases = {}
            self._lease_targets.clear()
            self.status = "Исходные настройки Ethernet восстановлены."
            self._update_targets()

        self._run(restore, restored, "Остановка DHCP и восстановление Ethernet…")

    def begin_shutdown(self):
        self.shutting_down = True
        self.timer.stop()
        self.discovery.stop()
        self.changed.emit()

    def cancel_shutdown(self):
        self.shutting_down = False
        self._shutdown_error = None
        self._shutdown_network_done = False
        self.network_pending = False
        self._update_targets()
        if self.server is not None:
            self.timer.start()
        self.changed.emit()

    def advance_shutdown(self):
        if self._shutdown_error:
            message, self._shutdown_error = self._shutdown_error, None
            raise RuntimeError(f"Не удалось восстановить Ethernet:\n{message}")
        if self.operation is not None or self.discovery.isRunning():
            return False
        if self._shutdown_network_done:
            self.shutdown_complete = True
            if self.window is not None:
                self.window.close()
            return True
        server = self.server

        def finish_network():
            if server is not None:
                stop_server(server)
            if self.configurator.has_backup():
                self.configurator.restore()

        def finished(_):
            self.server = None
            self.plan = None
            self._shutdown_network_done = True

        self._run(finish_network, finished, "Завершение работы LAN и восстановление Ethernet…")
        return False
