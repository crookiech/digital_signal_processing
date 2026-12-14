
from datetime import datetime

from PyQt6.QtCore import QIODeviceBase, pyqtSignal
from PyQt6.QtSerialPort import QSerialPort, QSerialPortInfo
from PyQt6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QMainWindow, QPlainTextEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from .internalUart import parse_frame
from ..shared.transport import claims

BAUD_RATES = ("9600", "19200", "38400", "57600", "115200", "230400")


class InternalDacWindow(QMainWindow):
    recording_kind = "internal_dac"
    sig_close = pyqtSignal()
    state_changed = pyqtSignal(bool, str, bool, object)

    def __init__(self, device=None):
        super().__init__()
        self.shutdown_complete = False
        self._claimed_port = ""
        self._recording_voltage = None
        self.setWindowTitle("Внутренний ЦАП")
        self.resize(720, 520)
        self.port = QSerialPort(self)
        self.port.readyRead.connect(self._read)
        self.port.errorOccurred.connect(self._port_error)
        self._buffer = bytearray()

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        row = QHBoxLayout()
        row.addWidget(QLabel("COM-порт:"))
        self.port_combo = QComboBox()
        self.port_combo.setMinimumWidth(260)
        row.addWidget(self.port_combo)
        self.refresh_button = QPushButton("Обновить")
        self.refresh_button.clicked.connect(self.refresh_ports)
        row.addWidget(self.refresh_button)
        row.addWidget(QLabel("Скорость:"))
        self.baud_combo = QComboBox()
        self.baud_combo.addItems(BAUD_RATES)
        self.baud_combo.setCurrentText("115200")
        row.addWidget(self.baud_combo)
        self.start_button = QPushButton("Начать чтение")
        self.start_button.clicked.connect(self.toggle_reading)
        row.addWidget(self.start_button)
        row.addStretch()
        layout.addLayout(row)

        self.value_label = QLabel("DAC: —")
        self.value_label.setStyleSheet("font-size: 22px;")
        layout.addWidget(self.value_label)
        self.regs_label = QLabel("CR: —   SR: —")
        layout.addWidget(self.regs_label)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setStyleSheet("QPlainTextEdit { background: white; color: #202020; }")
        self.log.setMaximumBlockCount(2000)
        layout.addWidget(self.log, 1)

        self.refresh_ports()

    # --- порты -----------------------------------------------------------
    def refresh_ports(self):
        current = self.port_combo.currentData()
        self.port_combo.clear()
        for info in QSerialPortInfo.availablePorts():
            self.port_combo.addItem(
                f"{info.portName()} — {info.description()}", info.portName()
            )
        # Виртуальный COM-порт ST-LINK выбираем автоматически.
        for index in range(self.port_combo.count()):
            if "stlink" in self.port_combo.itemText(index).lower().replace("-", ""):
                self.port_combo.setCurrentIndex(index)
                break
        if current is not None:
            index = self.port_combo.findData(current)
            if index >= 0:
                self.port_combo.setCurrentIndex(index)

    @property
    def is_connected(self):
        return self.port.isOpen()

    # --- чтение ----------------------------------------------------------
    def toggle_reading(self):
        if self.port.isOpen():
            self.stop_reading()
        else:
            self.start_reading()

    def start_reading(self):
        if self.shutdown_complete or self.port.isOpen():
            return
        name = self.port_combo.currentData()
        if not name:
            self.statusBar().showMessage("COM-порт не выбран")
            return
        if not claims.acquire(name, self):
            self.statusBar().showMessage("COM-порт занят другим окном приложения.")
            return
        self._claimed_port = name
        self.port.setPortName(name)
        self.port.setBaudRate(int(self.baud_combo.currentText()))
        self.port.setDataBits(QSerialPort.DataBits.Data8)
        self.port.setParity(QSerialPort.Parity.NoParity)
        self.port.setStopBits(QSerialPort.StopBits.OneStop)
        self.port.setFlowControl(QSerialPort.FlowControl.NoFlowControl)
        if not self.port.open(QIODeviceBase.OpenModeFlag.ReadOnly):
            claims.release(name, self)
            self._claimed_port = ""
            self.statusBar().showMessage(f"Не удалось открыть {name}: {self.port.errorString()}")
            return
        self._buffer.clear()
        self._recording_voltage = None
        self.start_button.setText("Остановить чтение")
        self.port_combo.setEnabled(False)
        self.baud_combo.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self.statusBar().showMessage(f"Чтение {name}, {self.baud_combo.currentText()} бод")
        self.state_changed.emit(True, "", False, ())

    def stop_reading(self):
        self._recording_voltage = None
        if self.port.isOpen():
            self.port.close()
        if self._claimed_port:
            claims.release(self._claimed_port, self)
            self._claimed_port = ""
        self._buffer.clear()
        self.start_button.setText("Начать чтение")
        self.port_combo.setEnabled(True)
        self.baud_combo.setEnabled(True)
        self.refresh_button.setEnabled(True)
        self.statusBar().showMessage("Чтение остановлено")
        self.state_changed.emit(False, "", False, ())

    def _read(self):
        self._buffer += bytes(self.port.readAll())
        while b"\n" in self._buffer:
            raw, _, rest = self._buffer.partition(b"\n")
            self._buffer = bytearray(rest)
            line = raw.decode("ascii", errors="replace").strip()
            if line:
                self._handle_line(line)
        if len(self._buffer) > 1024:      # мусор без перевода строки
            self._buffer.clear()

    def _handle_line(self, line):
        stamp = datetime.now().strftime("%H:%M:%S")
        try:
            frame = parse_frame(line)
        except ValueError as error:
            self.log.appendPlainText(f"{stamp}  ! {line}   ({error})")
            return
        self.value_label.setText(
            f"DAC: {frame.dor}  ({frame.voltage:.3f} В)   задано: {frame.dhr}"
        )
        self._recording_voltage = frame.voltage
        self.regs_label.setText(
            f"CR: 0x{frame.cr:04X} (канал {'включён' if frame.enabled else 'выключен'})"
            f"   SR: 0x{frame.sr:04X}"
        )
        self.log.appendPlainText(f"{stamp}  {line}")

    def _port_error(self, error):
        if error == QSerialPort.SerialPortError.ResourceError:   # плату выдернули
            self.stop_reading()
            self.statusBar().showMessage("Связь с платой потеряна")

    def device_unavailable(self):
        self.stop_reading()

    def start_recording_polling(self):
        if not self.is_connected:
            raise RuntimeError("Внутренний ЦАП не подключён.")
        # Firmware streams frames itself; never send an invented polling command.

    def recording_columns(self):
        return ("U, В (расчёт по DOR)",)

    def recording_values(self):
        return (self._recording_voltage,)

    def disconnect_instrument(self):
        self.stop_reading()

    def closeEvent(self, event):
        # Like other device windows, hide without discarding the active session.
        event.accept()

    def advance_shutdown(self):
        if not self.shutdown_complete:
            self.stop_reading()
            self.shutdown_complete = True
            self.close()
        return True

    def resource_managers(self):
        return ()

    def release_manager_references(self):
        pass
