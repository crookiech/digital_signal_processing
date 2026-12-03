"""Shared LAN settings; closing this view leaves the service running."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMainWindow,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
    QHeaderView,
)

from ..multimeter.network_utils import build_lan_plan
from .discovery import normalize_ip


class LanWindow(QMainWindow):
    def __init__(self, service):
        super().__init__()
        self.service = service
        self._adapter_signature = None
        self._displayed_plan = None
        self.setWindowTitle("Настройка LAN мультиметров")
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.resize(720, 610)
        self.setMinimumSize(600, 500)
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        form = QFormLayout()
        self.adapter_combo = QComboBox()
        self.adapter_combo.setMinimumContentsLength(24)
        self.adapter_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.adapter_combo.currentIndexChanged.connect(self._select_adapter)
        self.refresh_button = QPushButton("Обновить адаптеры")
        self.refresh_button.clicked.connect(service.refresh_adapters)
        adapter_row = QHBoxLayout()
        adapter_row.addWidget(self.adapter_combo, 1)
        adapter_row.addWidget(self.refresh_button)
        form.addRow("Ethernet:", adapter_row)
        self.fields = {}
        for key, title in (
            ("server_ip", "IP компьютера:"), ("mask", "Маска подсети:"),
            ("pool_start", "Начало пула DHCP:"), ("pool_end", "Конец пула DHCP:"),
        ):
            field = QLineEdit()
            self.fields[key] = field
            form.addRow(title, field)
        layout.addLayout(form)
        hint = QLabel(
            "В полях указаны настройки для применения; текущий IP виден в строке Ethernet. "
            "Для статического IP прибора примените IP ПК без запуска DHCP."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        controls = QHBoxLayout()
        self.apply_button = QPushButton("Применить IP ПК")
        self.start_button = QPushButton("Запустить DHCP")
        self.stop_button = QPushButton("Остановить DHCP")
        self.restore_button = QPushButton("Восстановить Ethernet")
        self.start_button.clicked.connect(self._start)
        self.apply_button.clicked.connect(self._apply_static)
        self.stop_button.clicked.connect(service.stop)
        self.restore_button.clicked.connect(service.restore)
        for button in (self.apply_button, self.start_button, self.stop_button, self.restore_button):
            controls.addWidget(button)
        layout.addLayout(controls)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(40)
        layout.addWidget(self.status)
        manual = QHBoxLayout()
        self.manual_ip = QLineEdit()
        self.manual_ip.setPlaceholderText("IP прибора со статическим адресом или внешним DHCP")
        self.add_button = QPushButton("Добавить по IP")
        self.add_button.clicked.connect(self._add_manual)
        self.manual_ip.returnPressed.connect(self._add_manual)
        manual.addWidget(self.manual_ip, 1)
        manual.addWidget(self.add_button)
        layout.addLayout(manual)
        hint = QLabel(
            "Выдача IP не означает подключение для измерений. После определения "
            "мультиметра его серая карточка появится в главном меню."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.clients = QTableWidget(0, 4)
        self.clients.setHorizontalHeaderLabels(["IP", "MAC", "Источник адреса", "Проверка прибора"])
        self.clients.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.clients.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.clients.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.clients.setMinimumHeight(140)
        layout.addWidget(self.clients, 1)
        service.changed.connect(self.update_state)
        self.update_state()

    def _select_adapter(self):
        if self.service.plan is not None:
            return
        selected = next((a for a in self.service.adapters
                         if a["guid"] == self.adapter_combo.currentData()), None)
        if selected is None:
            return
        try:
            plan = build_lan_plan(selected, self.service.all_adapters)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        for key, field in self.fields.items():
            field.setText(plan[key])

    def _start(self):
        guid = self.adapter_combo.currentData()
        if not guid:
            self.status.setText("Выберите физический Ethernet-адаптер.")
            return
        self.service.start(guid, {key: field.text().strip()
                                  for key, field in self.fields.items()})

    def _add_manual(self):
        try:
            address = normalize_ip(self.manual_ip.text())
            self.service.add_manual(address, self.adapter_combo.currentData())
        except ValueError as exc:
            self.status.setText(f"Некорректный IP: {exc}")
        else:
            self.manual_ip.clear()

    def _apply_static(self):
        guid = self.adapter_combo.currentData()
        if not guid:
            self.status.setText("Выберите физический Ethernet-адаптер.")
            return
        self.service.configure_static(guid, {
            key: self.fields[key].text().strip() for key in ("server_ip", "mask")
        })

    def update_state(self):
        service = self.service
        self.setEnabled(not service.shutting_down)
        signature = repr(service.adapters)
        if signature != self._adapter_signature:
            previous = self.adapter_combo.currentData() or service.settings.value("lan/adapter", "")
            self._adapter_signature = signature
            self.adapter_combo.blockSignals(True)
            self.adapter_combo.clear()
            for adapter in service.adapters:
                addresses = ", ".join(a["ip"] for a in adapter["addresses"]) or "нет IPv4"
                cable = "подключён" if adapter["connected"] else "нет кабеля"
                self.adapter_combo.addItem(f"{adapter['name']} · {addresses} · {cable}", adapter["guid"])
            index = self.adapter_combo.findData(previous)
            connected = [a for a in service.adapters if a["connected"]]
            if index < 0 and len(connected) == 1:
                index = self.adapter_combo.findData(connected[0]["guid"])
            self.adapter_combo.setCurrentIndex(index)
            self.adapter_combo.blockSignals(False)
            self._select_adapter()
        if self._displayed_plan is not None and service.plan is None:
            self._select_adapter()
        if service.plan is not None and service.plan is not self._displayed_plan:
            for key, field in self.fields.items():
                field.setText(service.plan[key])
        self._displayed_plan = service.plan
        busy = service.operation is not None or service.network_pending
        editable = not busy and service.plan is None
        self.adapter_combo.setEnabled(editable)
        self.refresh_button.setEnabled(editable)
        for key, field in self.fields.items():
            field.setEnabled(editable or (
                not busy and service.plan is not None
                and "capture_interface" not in service.plan
                and key in ("pool_start", "pool_end")
            ))
        self.apply_button.setEnabled(editable and bool(self.adapter_combo.currentData())
                                     and not service.configurator.has_backup())
        self.manual_ip.setEnabled(not busy)
        self.add_button.setEnabled(not busy)
        self.start_button.setEnabled(not busy and service.server is None
                                     and bool(self.adapter_combo.currentData())
                                     and (service.plan is not None or not service.configurator.has_backup()))
        self.stop_button.setEnabled(not busy and service.server is not None)
        self.restore_button.setEnabled(not busy and (
            service.plan is not None or service.configurator.has_backup()
        ))
        self.status.setText(service.status)
        rows = [(ip, mac, "DHCP приложения") for mac, ip in sorted(service.leases.items())]
        rows += [(ip, "—", "Указан вручную") for ip in sorted(service.manual_targets)
                 if ip not in service.leases.values() and ip in service.recognized_targets]
        displayed = {row[0] for row in rows}
        rows += [(ip, "—", "Найден в сети") for ip in sorted(service._observed_targets)
                 if ip not in displayed and ip in service.recognized_targets]
        self.clients.setRowCount(len(rows))
        for row, values in enumerate(rows):
            for column, value in enumerate(values):
                self.clients.setItem(row, column, QTableWidgetItem(value))
            status, detail = service.probes.get(values[0], ("Ожидание проверки", ""))
            cell = QTableWidgetItem(status)
            cell.setToolTip(detail)
            self.clients.setItem(row, 3, cell)
