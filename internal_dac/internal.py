from datetime import datetime

from PyQt6.QtCore import QIODeviceBase, Qt, QTimer, pyqtSignal
from PyQt6.QtSerialPort import QSerialPort, QSerialPortInfo
from PyQt6.QtWidgets import (
    QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QMainWindow,
    QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from .internalUart import parse_frame

BAUD_RATES = ("9600", "19200", "38400", "57600", "115200", "230400")


class InternalDacWindow(QMainWindow):
    sig_close = pyqtSignal()

    def __init__(self, device=None):
        super().__init__()
        self.shutdown_complete = False
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setWindowTitle("Внутренний ЦАП")
        self.resize(720, 560)
        self.port = QSerialPort(self)
        self.port.readyRead.connect(self._read)
        self.port.errorOccurred.connect(self._port_error)
        self._buffer = bytearray()
        self._last_frame = None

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

        # --- кнопка настройки ЦАП ---
        self.settings_button = QPushButton("Настройка ЦАП…")
        self.settings_button.clicked.connect(self._open_settings)
        row.addWidget(self.settings_button)

        row.addStretch()
        layout.addLayout(row)
        # --- панель параметров (вместо value_label / regs_label) ---
        params_box = QGroupBox("Параметры ЦАП")
        form = QFormLayout(params_box)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self._param_labels = {}
        for key in ("Задано (DHR12R1)", "На выходе (DOR1)", "CR", "Канал 1",
                    "DMA", "Триггер", "SR", "DMA underrun", "Калибровка"):
            label = QLabel("—")
            label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            self._param_labels[key] = label
            form.addRow(key + ":", label)
        layout.addWidget(params_box)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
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
        name = self.port_combo.currentData()
        if not name:
            self.statusBar().showMessage("COM-порт не выбран")
            return
        self.port.setPortName(name)
        self.port.setBaudRate(int(self.baud_combo.currentText()))
        self.port.setDataBits(QSerialPort.DataBits.Data8)
        self.port.setParity(QSerialPort.Parity.NoParity)
        self.port.setStopBits(QSerialPort.StopBits.OneStop)
        self.port.setFlowControl(QSerialPort.FlowControl.NoFlowControl)
        if not self.port.open(QIODeviceBase.OpenModeFlag.ReadWrite):
            self.statusBar().showMessage(
                f"Не удалось открыть {name}: {self.port.errorString()}"
            )
            return
        self._buffer.clear()
        self.start_button.setText("Остановить чтение")
        self.port_combo.setEnabled(False)
        self.baud_combo.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self.statusBar().showMessage(
            f"Чтение {name}, {self.baud_combo.currentText()} бод"
        )

    def stop_reading(self):
        if self.port.isOpen():
            self.port.close()
        self.start_button.setText("Начать чтение")
        self.port_combo.setEnabled(True)
        self.baud_combo.setEnabled(True)
        self.refresh_button.setEnabled(True)
        self.statusBar().showMessage("Чтение остановлено")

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
        self._last_frame = frame
        for key, value in frame.describe().items():
            self._param_labels[key].setText(value)
        self.log.appendPlainText(f"{stamp}  {line}")

    def _port_error(self, error):
        if error == QSerialPort.SerialPortError.ResourceError:   # плату выдернули
            QTimer.singleShot(0, self.stop_reading)
            self.statusBar().showMessage("Связь с платой потеряна")

    def device_unavailable(self):
        self.stop_reading()

    def disconnect_instrument(self):
        self.stop_reading()

    # --- shutdown-контракт SessionManager --------------------------------
    def closeEvent(self, event):
        self.stop_reading()
        event.accept()

    def advance_shutdown(self):
        if self.shutdown_complete:
            return True
        self.stop_reading()
        if self.port.isOpen():
            return False
        self.shutdown_complete = True
        self.close()
        return True

    def resource_managers(self):
        return ()

    def release_manager_references(self):
        pass
    def _open_settings(self):
        if not self.port.isOpen():
            self.statusBar().showMessage("Сначала откройте порт")
            return
        from .settings_dialog import DacSettingsDialog
        current_mv = self._last_frame.dhr * 3300 // 4095 if self._last_frame else 0
        dlg = DacSettingsDialog(self._send_set_voltage, current_mv, self)
        dlg.exec()

    def _send_set_voltage(self, mv: int):
        body = f"SET,{mv}"
        cs = 0
        for ch in body.encode("ascii"):
            cs ^= ch
        self.port.write(f"${body}*{cs:02X}\r\n".encode("ascii"))