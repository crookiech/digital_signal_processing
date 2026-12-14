"""Matvey's GUI integrated into the existing application-owned session."""
import json
import math
from pathlib import Path
import pyvisa
from PyQt6.QtCore import Qt, QThread, QStandardPaths, pyqtSignal
from PyQt6.QtWidgets import QMainWindow, QMessageBox, QPushButton
from ..shared.transport import claims, open_meter
from .controls import CalibrationDialog
from .dac_controller import DACController
from .calibration import DACCalibrator


class CalibrationWorker(QThread):
    message = pyqtSignal(str)

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel

    def run(self):
        try:
            DACCalibrator(self.panel.dac, self.panel.dmm, self.message.emit,
                          self.panel.profile_path, self.isInterruptionRequested).run()
            self.message.emit("Калибровка завершена; коэффициенты отправлены в STM32.")
        except Exception as exc:
            self.message.emit(f"Ошибка калибровки: {exc}")


class DacControls(CalibrationDialog):
    connection_changed = pyqtSignal()
    def __init__(self):
        self.worker = None
        self.dmm_resource = self.dac_resource = ""
        self.profile_path = (Path(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.GenericDataLocation)) /
            "MyLab" / "MeasurementSystem" / "dac" / "calibration_data.json")
        super().__init__()
        self.profile_button = QPushButton("Применить сохранённые коэффициенты")
        self.profile_button.clicked.connect(self.apply_profile)
        self.layout().insertWidget(5, self.profile_button)
        self.stop_button = QPushButton("Остановить калибровку")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.cancel)
        self.layout().addWidget(self.stop_button)
        self.disconnect_button = QPushButton("Отключить DMM и STM32")
        self.disconnect_button.clicked.connect(self.disconnect_devices)
        self.layout().addWidget(self.disconnect_button)

    def _manager(self):
        if self.rm is None:
            try:
                self.rm = pyvisa.ResourceManager("@ivi")
            except Exception:
                self.rm = pyvisa.ResourceManager("@py")
        return self.rm

    def find_dmm(self):
        try:
            resources = []
            for resource in self._manager().list_resources():
                with claims.temporary(resource) as acquired:
                    if not acquired:
                        continue
                    try:
                        instrument, identity = open_meter(self.rm, resource)
                        instrument.close()
                        resources.append(resource)
                        self.log(f"{resource}: {identity}")
                    except Exception:
                        pass
            if resources:
                self.dmm_res_edit.setText(resources[0])
            else:
                self.log("Свободный DMM не найден. Укажите ресурс вручную.")
        except Exception as exc:
            self.log(f"Ошибка поиска: {exc}")

    def connect_dmm(self):
        if self.dmm is not None:
            self.log("Сначала отключите текущий DMM.")
            return
        resource = self.dmm_res_edit.text().strip()
        if not resource:
            self.find_dmm()
            resource = self.dmm_res_edit.text().strip()
        if not resource or not claims.acquire(resource, self):
            self.log("Укажите свободный DMM. Отключите его в другом окне приложения.")
            return
        try:
            self.dmm, identity = open_meter(self._manager(), resource)
            self.dmm.timeout = 5000
            self.dmm_resource = resource
            self.lbl_dmm_status.setText(f"DMM: {identity}")
        except Exception as exc:
            claims.release(resource, self)
            self.log(f"Ошибка DMM: {exc}")

    def connect_stm(self):
        if self.dac is not None:
            self.log("Сначала отключите текущую STM32.")
            return
        port = self.combo_port.currentText().strip()
        if not port or not claims.acquire(port, self):
            self.log("Выберите свободный COM-порт STM32.")
            return
        try:
            self.dac = DACController(port)
            self.dac_resource = port
            self.lbl_stm_status.setText(f"STM32: подключена ({port})")
            self.log("Порт открыт; выход не изменялся. Задайте код или напряжение явно.")
            self.connection_changed.emit()
        except Exception as exc:
            claims.release(port, self)
            self.log(f"Ошибка STM32: {exc}")

    def run_calibration(self):
        if self.worker is not None:
            return
        if self.dmm is None or self.dac is None:
            self.log("Подключите DMM и STM32.")
            return
        if QMessageBox.question(self, "Калибровка",
                "Отключите нагрузку, подключите выход ЦАП к входу напряжения DMM.\n"
                "Будут изменены настройки DMM и выход ЦАП (коды 0–4095). Продолжить?"
                ) != QMessageBox.StandardButton.Yes:
            return
        self.log_view.clear()
        for button in self.findChildren(QPushButton):
            button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.worker = CalibrationWorker(self)
        self.worker.message.connect(self.log)
        self.worker.finished.connect(self._calibration_finished)
        self.worker.start()

    def cancel(self):
        if self.worker is not None:
            self.worker.requestInterruption()

    def _calibration_finished(self):
        self.worker.deleteLater()
        self.worker = None
        for button in self.findChildren(QPushButton):
            button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.log("Выход остался на последнем установленном коде.")

    def apply_profile(self):
        try:
            if self.dac is None:
                raise RuntimeError("Подключите STM32.")
            path = self.profile_path if self.profile_path.exists() else Path(
                __file__).with_name("calibration_data.json")
            data = json.loads(path.read_text(encoding="utf-8"))
            a, b = data["a"], data["b"]
            if len(a) != 5 or len(b) != 5 or not all(
                    math.isfinite(v) for v in a + b) or any(v <= 0 for v in a):
                raise ValueError("Некорректные коэффициенты калибровки.")
            self.log(self.dac.set_calibration(a, b))
        except Exception as exc:
            self.log(f"Ошибка применения профиля: {exc}")

    def disconnect_devices(self):
        if self.worker is not None:
            return
        for name in ("dac", "dmm"):
            instrument = getattr(self, name)
            if instrument is not None:
                instrument.close()
                setattr(self, name, None)
            resource = getattr(self, name + "_resource")
            if resource:
                claims.release(resource, self)
                setattr(self, name + "_resource", "")
        self.lbl_dmm_status.setText("DMM: не подключён")
        self.lbl_stm_status.setText("STM32: не подключена")
        self.connection_changed.emit()


class DacWindow(QMainWindow):
    recording_kind = "converter"
    state_changed = pyqtSignal(bool, str, bool, object)
    def __init__(self):
        super().__init__()
        self.shutdown_complete = False
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setWindowTitle("ЦАП/АЦП — управление STM32 и калибровка")
        self.resize(1000, 750)
        self.panel = DacControls()
        self.panel.connection_changed.connect(
            lambda: self.state_changed.emit(bool(self.is_connected), "", False, ()))
        self.panel.setWindowFlags(Qt.WindowType.Widget)
        self.setCentralWidget(self.panel)

    def closeEvent(self, event):
        # The session manager owns this window. Closing it only hides the view.
        event.accept()

    @property
    def is_connected(self):
        dac = self.panel.dac
        return dac is not None and dac.ser.is_open

    def start_recording_polling(self):
        if not self.is_connected:
            raise RuntimeError("ЦАП/АЦП не подключён.")
        # The existing firmware confirms output commands but has no ADC query.

    def recording_columns(self):
        return ("U, В (задание/расчёт)",)

    def recording_values(self):
        dac = self.panel.dac
        return (dac.recording_voltage if dac is not None else None,)

    def advance_shutdown(self):
        """Stop device work before returning True; see README.md for integration."""
        if self.shutdown_complete:
            return True
        if self.panel.worker is not None:
            self.panel.cancel()
            return False
        self.panel.disconnect_devices()
        self.shutdown_complete = True
        self.close()
        return True

    def resource_managers(self):
        """Return owned VISA managers once the module uses them."""
        return (self.panel.rm,) if self.panel.rm is not None else ()

    def release_manager_references(self):
        """Clear VISA manager references after SessionManager has closed them."""
        self.panel.rm = None
