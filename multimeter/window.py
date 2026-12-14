from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QComboBox, QLabel, QMessageBox
from ..shared.transport import claims, open_meter, port_label

from .main_window import MultimeterApp


class MultimeterWindow(MultimeterApp):
    recording_kind = "multimeter"
    state_changed = pyqtSignal(bool, str, bool, object)
    connection_lost = pyqtSignal()

    def __init__(self, device=None):
        self.bound_device = device
        self.lan_service = None
        self.identity = ""
        self._claimed_resource = ""
        self._unavailable = False
        self._disconnecting = False
        super().__init__()
        self.shutdown_complete = False
        self._restoring_for_exit = False
        self._shutdown_error = None
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        if device is not None:
            self.setWindowTitle(device.name)
            self.baud_combo = QComboBox()
            self.baud_combo.addItems(["9600", "19200", "38400", "57600", "115200"])
            self.baud_combo.setCurrentText(
                self.settings.value(f"serial_baud/{device.key}", str(device.baud_rate))
            )
            self.serial_group.layout().addRow("Бод:", self.baud_combo)
            if device.interface == "RS":
                self.radio_rs232.setChecked(True)
            elif device.interface == "LAN":
                self.radio_lan.setChecked(True)
                self.ip_edit.setText(device.resource.split("::")[1])
            else:
                self.radio_usb.setChecked(True)
            self.refresh_com_ports()
            self.update_controls()
        self.health_timer = QTimer(self)
        self.health_timer.setInterval(2000)
        self.health_timer.timeout.connect(self._check_connection)
        if device is not None:
            self.health_timer.start()

    def init_ui(self):
        super().init_ui()
        self.connection_address = QLabel()
        self.connection_address.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout = self.btn_connect.parentWidget().layout()
        layout.insertWidget(layout.indexOf(self.btn_connect), self.connection_address)
        self._update_connection_summary()

    def _update_connection_summary(self):
        if not hasattr(self, "connection_address"):
            return
        compact = self.bound_device is not None and self.bound_device.interface == "LAN"
        for radio in (self.radio_usb, self.radio_lan, self.radio_rs232):
            radio.setVisible(not compact)
        self.lan_group.setVisible(self.radio_lan.isChecked() and not compact)
        self.connection_address.setVisible(compact)
        if compact:
            fields = self.bound_device.resource.split("::")
            address = fields[1] if len(fields) > 1 else "—"
            self.connection_address.setText(f"LAN · IP: {address}")

    def update_interface_fields(self):
        super().update_interface_fields()
        self._update_connection_summary()

    def refresh_adapters(self):
        if self.bound_device is None and self.lan_service is None:
            super().refresh_adapters()

    def set_lan_service(self, service):
        self.lan_service = service
        form = self.lan_group.layout()
        # Keep only the device address and a link to the application-owned LAN
        # settings. No instrument window owns or restores the shared Ethernet.
        for row in range(form.rowCount()):
            form.setRowVisible(row, False)
        form.setRowVisible(self.ip_edit, True)
        form.setRowVisible(self.btn_start_dhcp, True)
        form.setRowVisible(self.lan_state, True)
        self.btn_start_dhcp.setText("Общие настройки LAN")
        self.lan_state.setText("DHCP и Ethernet настраиваются в общем окне LAN.")
        self.update_controls()

    def toggle_dhcp_server(self):
        if self.lan_service is not None:
            self.lan_service.show_requested.emit()
        else:
            super().toggle_dhcp_server()

    def restore_lan(self):
        if self.lan_service is not None:
            self.lan_service.restore()
        else:
            super().restore_lan()

    def refresh_com_ports(self):
        if self.bound_device is None:
            return super().refresh_com_ports()
        self.combo_com.clear()
        self.combo_com.addItem(port_label(self.bound_device.resource))

    def refresh_bound_device(self):
        if self.bound_device is None or self.is_connected:
            return
        interface = self.bound_device.interface
        radio = {"LAN": self.radio_lan, "RS": self.radio_rs232}.get(interface, self.radio_usb)
        radio.setChecked(True)
        self.refresh_com_ports()
        self.update_controls()

    def update_controls(self):
        super().update_controls()
        if self.lan_service is not None:
            self.btn_start_dhcp.setEnabled(not self.lan_service.shutting_down)
        if self.bound_device is not None:
            for widget in (self.radio_usb, self.radio_lan, self.radio_rs232,
                           self.combo_com, self.btn_refresh_com):
                widget.setEnabled(False)
            if hasattr(self, "baud_combo"):
                self.baud_combo.setEnabled(
                    self.bound_device.interface == "RS"
                    and not self.is_connected and self.operation is None
                )
            if self.bound_device.interface == "LAN":
                fields = self.bound_device.resource.split("::")
                self.ip_edit.setText(fields[1] if len(fields) > 1 else "")
                self.ip_edit.setEnabled(False)
        self._update_connection_summary()

    def get_resource_name(self):
        if self.bound_device is not None:
            return self.bound_device.resource
        return super().get_resource_name()

    def get_connection_profile_id(self):
        if self.bound_device is not None:
            return f"physical_{self.bound_device.key}"
        return super().get_connection_profile_id()

    def toggle_connection(self):
        if (not self.is_connected and self.radio_lan.isChecked()
                and self.lan_service is not None and (
                    self.lan_service.network_pending or self.lan_service.restoring
                    or self.lan_service.shutting_down)):
            self.statusBar().showMessage("Дождитесь завершения настройки Ethernet.")
            return
        if self.bound_device is None:
            if not self.is_connected:
                resource = self.get_resource_name()
                if resource and not claims.acquire(resource, self):
                    QMessageBox.information(self, "Подключение", "Порт занят другим окном.")
                    return
                self._claimed_resource = resource or ""
                self._unavailable = False
            return super().toggle_connection()
        if self.is_connected:
            self.disconnect_instrument()
            return
        if self.operation is not None:
            return
        if not self.bound_device.present:
            QMessageBox.information(self, "Подключение", "Устройство не подключено")
            return
        resource = self.get_resource_name()
        if not claims.acquire(resource, self):
            QMessageBox.information(
                self, "Подключение",
                "Порт занят другим окном или поиском USB. Повторите подключение.",
            )
            return
        self._claimed_resource = resource
        self._unavailable = False
        baud = int(self.baud_combo.currentText())
        self.settings.setValue(f"serial_baud/{self.bound_device.key}", str(baud))
        self.run_operation(
            lambda: open_meter(self.rm, resource, baud),
            lambda result: self.instrument_connected(result, resource),
            self._connection_failed,
        )

    def _connection_failed(self, message):
        claims.release(self._claimed_resource, self)
        self._claimed_resource = ""
        self.statusBar().showMessage(message)
        QMessageBox.warning(self, "Подключение", message)

    def instrument_connected(self, result, resource_name):
        self.identity = result[1]
        if self.bound_device is not None and hasattr(self, "identity_validator"):
            try:
                self.identity_validator(self.identity)
            except ValueError as exc:
                result[0].close()
                self._connection_failed(str(exc))
                return
        super().instrument_connected(result, resource_name)
        if self._unavailable:
            self.disconnect_instrument()
        self._publish_state()

    def _publish_state(self):
        if self._disconnecting:
            return
        self.state_changed.emit(
            self.is_connected, self.identity,
            self.is_connected and self.is_logging_to_file, (),
        )

    def start_recording_polling(self):
        if not self.is_connected:
            raise RuntimeError("Мультиметр не подключён.")
        if self.worker is None:
            self.start_measurement()

    def set_recording_interval(self, interval_ms):
        self.measure_interval = interval_ms
        if self.worker is not None:
            # The worker reads this duration between complete request/reply
            # pairs. No restart, extra READ? or configuration I/O is needed.
            self.worker.interval = interval_ms / 1000

    def recording_columns(self):
        unit = {"VOLT:DC": "U, В", "CURR:DC": "I, А", "RES": "R, Ом"}
        return (unit.get(self.current_func, self.unit_label.text()),)

    def recording_values(self):
        reading = self._recording_reading
        if self.worker is None or reading is None or reading[1] != self.current_func:
            return (None,)
        return (reading[0],)

    def start_file_logging(self, file_path, *, prepared_file=None):
        super().start_file_logging(file_path, prepared_file=prepared_file)
        self._publish_state()

    def toggle_logging_to_file(self):
        super().toggle_logging_to_file()
        self._publish_state()

    def stop_file_logging(self):
        super().stop_file_logging()
        self._publish_state()

    def disconnect_instrument(self):
        self._recording_reading = None
        self._disconnecting = True
        try:
            if self.bound_device is not None or self.radio_lan.isChecked():
                self.stop_file_logging()
            super().disconnect_instrument()
        finally:
            self._disconnecting = False
        claims.release(self._claimed_resource, self)
        self._claimed_resource = ""
        self._publish_state()

    def device_unavailable(self):
        self._unavailable = True
        if self.operation is None:
            self.disconnect_instrument()
            self.statusBar().showMessage("Устройство не подключено")

    def operation_finished(self):
        super().operation_finished()
        if self._unavailable and self.is_connected:
            self.disconnect_instrument()

    def _check_connection(self):
        if (not self.is_connected or self.worker is not None
                or self.operation is not None or self.shutdown_complete):
            return
        # Idle devices also need a liveness check; active polling supplies errors itself.
        self.run_operation(
            lambda: self.instrument.query("*IDN?").strip(),
            self._health_received,
            self._health_failed,
        )

    def _health_received(self, identity):
        if identity != self.identity:
            self._health_failed("Изменился ответ прибора. Подключитесь заново.")

    def _health_failed(self, message):
        self.disconnect_instrument()
        self.connection_lost.emit()
        self.statusBar().showMessage(f"Связь с прибором потеряна: {message}")

    def on_worker_error(self, message):
        if self.bound_device is None:
            return super().on_worker_error(message)
        self._health_failed(message)

    def closeEvent(self, event):
        # Closing only dismisses the view; the application owns the session.
        self.save_device_profile()
        self.save_settings()
        event.accept()

    def operation_failed(self, message):
        if not self.is_connected:
            claims.release(self._claimed_resource, self)
            self._claimed_resource = ""
        if self._restoring_for_exit:
            self._shutdown_error = message
            self.set_lan_message(message)
            return
        super().operation_failed(message)

    def advance_shutdown(self):
        if self.shutdown_complete:
            return True
        if self._shutdown_error:
            message = self._shutdown_error
            self._shutdown_error = None
            self._restoring_for_exit = False
            raise RuntimeError(f"Не удалось восстановить Ethernet:\n{message}")
        if self.operation is not None:
            return False
        if self.lan_service is None and self.lan_configurator.has_backup():
            if self._restoring_for_exit:
                self._restoring_for_exit = False
                raise RuntimeError("Исходные настройки Ethernet пока не восстановлены.")
            self._restoring_for_exit = True
            self.restore_lan()
            return False
        self.stop_file_logging()
        self.health_timer.stop()
        self.save_settings()
        self.disconnect_instrument()
        self.stop_dhcp()
        self.shutdown_complete = True
        self.close()
        return True

    def resource_managers(self):
        return (self.rm,)

    def release_manager_references(self):
        self.rm = None
