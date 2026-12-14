import sys
import pyvisa
from PyQt6.QtWidgets import (QApplication, QDialog, QVBoxLayout, QHBoxLayout, 
                             QComboBox, QPushButton, QTextEdit, QLabel, 
                             QMessageBox, QLineEdit, QGroupBox)
from PyQt6.QtCore import Qt

from .dac_controller import DACController, list_com_ports
from .calibration import DACCalibrator

class CalibrationDialog(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Калибровка ЦАП и Управление")
        self.resize(750, 650)
        self.rm = None
        self.dmm = None
        self.dac = None
        
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)

        # ==================== БЛОК DMM ====================
        dmm_layout = QHBoxLayout()
        self.dmm_res_edit = QLineEdit()
        self.dmm_res_edit.setPlaceholderText("Ресурс DMM (оставьте пустым для поиска)")
        
        btn_find_dmm = QPushButton("Найти DMM")
        btn_find_dmm.clicked.connect(self.find_dmm)
        
        btn_connect_dmm = QPushButton("Подключить DMM")
        btn_connect_dmm.clicked.connect(self.connect_dmm)
        
        dmm_layout.addWidget(QLabel("DMM:"))
        dmm_layout.addWidget(self.dmm_res_edit)
        dmm_layout.addWidget(btn_find_dmm)
        dmm_layout.addWidget(btn_connect_dmm)
        layout.addLayout(dmm_layout)
        
        self.lbl_dmm_status = QLabel("DMM: не подключен")
        self.lbl_dmm_status.setStyleSheet("color: #a33;")
        layout.addWidget(self.lbl_dmm_status)

        # ==================== БЛОК STM32 ====================
        stm_layout = QHBoxLayout()
        self.combo_port = QComboBox()
        self.combo_port.addItems(list_com_ports())
        
        btn_refresh = QPushButton("Обновить")
        btn_refresh.clicked.connect(self.refresh_ports)
        
        btn_connect_stm = QPushButton("Подключить STM32")
        btn_connect_stm.clicked.connect(self.connect_stm)
        
        stm_layout.addWidget(QLabel("COM STM32:"))
        stm_layout.addWidget(self.combo_port)
        stm_layout.addWidget(btn_refresh)
        stm_layout.addWidget(btn_connect_stm)
        layout.addLayout(stm_layout)
        
        self.lbl_stm_status = QLabel("STM32: не подключен")
        self.lbl_stm_status.setStyleSheet("color: #a33;")
        layout.addWidget(self.lbl_stm_status)

        # ==================== БЛОК КАЛИБРОВКИ ====================
        self.btn_calibrate = QPushButton("Запустить автоматическую калибровку (6 точек)")
        self.btn_calibrate.clicked.connect(self.run_calibration)
        self.btn_calibrate.setStyleSheet("font-weight: bold; padding: 8px;")
        layout.addWidget(self.btn_calibrate)

        # ==================== БЛОК УПРАВЛЕНИЯ ====================
        control_group = QGroupBox("Ручное управление ЦАП")
        control_layout = QHBoxLayout()

        # --- Колонка 1: Вольты ---
        v_layout = QHBoxLayout()
        v_layout.addWidget(QLabel("Напряжение (мВ):"))
        self.voltage_input = QLineEdit("1500")
        v_layout.addWidget(self.voltage_input)
        self.btn_set_voltage = QPushButton("Выдать (мВ)")
        self.btn_set_voltage.clicked.connect(self.set_voltage)
        v_layout.addWidget(self.btn_set_voltage)
        
        # --- Колонка 2: Коды ---
        c_layout = QHBoxLayout()
        c_layout.addWidget(QLabel("код (0-4095):"))
        self.code_input = QLineEdit("2048")
        c_layout.addWidget(self.code_input)
        self.btn_set_code = QPushButton("Выдать (Код)")
        self.btn_set_code.clicked.connect(self.set_code)
        c_layout.addWidget(self.btn_set_code)

        # Собираем колонки в один горизонтальный слой
        control_layout.addLayout(v_layout)
        control_layout.addSpacing(20) # Отступ между колонками
        control_layout.addLayout(c_layout)
        
        control_group.setLayout(control_layout)
        layout.addWidget(control_group)

        # ==================== ЛОГ ====================
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setStyleSheet("font-family: Consolas; font-size: 11px; background: white; color: #202020;")
        layout.addWidget(self.log_view)

    def refresh_ports(self):
        selected = self.combo_port.currentText()
        self.combo_port.clear()
        self.combo_port.addItems(list_com_ports())
        if self.combo_port.findText(selected) >= 0:
            self.combo_port.setCurrentText(selected)

    # ---------- ЛОГИКА DMM ----------
    def find_dmm(self):
        try:
            self.rm = pyvisa.ResourceManager('@ivi') if not self.rm else self.rm
            res = [r for r in self.rm.list_resources() if "USB" in r]
            if res:
                QMessageBox.information(self, "Найдено", "\n".join(res))
            else:
                QMessageBox.warning(self, "Поиск", "DMM не найден")
        except Exception as e:
            QMessageBox.critical(self, "Ошибка", str(e))

    def connect_dmm(self):
        try:
            if not self.rm:
                self.rm = pyvisa.ResourceManager('@ivi')
            
            res = self.dmm_res_edit.text().strip()
            if not res:
                res_list = [r for r in self.rm.list_resources() if "USB" in r]
                if not res_list:
                    raise Exception("USB прибор не найден.")
                res = res_list[0]
                self.dmm_res_edit.setText(res)

            self.dmm = self.rm.open_resource(res)
            self.dmm.timeout = 5000
            self.dmm.write_termination = "\n"
            self.dmm.read_termination = "\n"
            
            idn = self.dmm.query('*IDN?').strip()
            self.lbl_dmm_status.setText(f"DMM: {idn}")
            self.lbl_dmm_status.setStyleSheet("color: #2a7;")
        except Exception as e:
            QMessageBox.critical(self, "Ошибка DMM", str(e))

    # ---------- ЛОГИКА STM32 ----------
    def connect_stm(self):
        try:
            port = self.combo_port.currentText().strip()
            if not port:
                raise Exception("Выберите COM-порт")
            
            self.dac = DACController(port)
            self.dac.set_code(0) # Проверка связи
            
            self.lbl_stm_status.setText(f"STM32: подключен ({port})")
            self.lbl_stm_status.setStyleSheet("color: #2a7;")
        except Exception as e:
            QMessageBox.critical(self, "Ошибка STM32", str(e))

    # ---------- КАЛИБРОВКА ----------
    def log(self, text):
        self.log_view.append(text)
        self.log_view.verticalScrollBar().setValue(self.log_view.verticalScrollBar().maximum())

    def run_calibration(self):
        if not self.dmm or not self.dac:
            QMessageBox.warning(self, "Ошибка", "Подключите DMM и STM32!")
            return
            
        self.btn_calibrate.setEnabled(False)
        self.log_view.clear()
        
        try:
            cal = DACCalibrator(self.dac, self.dmm, log=self.log)
            codes, volts, a_list, b_list = cal.run()
            self.log("\n=== УСПЕХ! Коэффициенты применены к STM32 ===")
            
        except Exception as e:
            self.log(f"\nОШИБКА: {e}")
            QMessageBox.critical(self, "Ошибка калибровки", str(e))
        finally:
            self.btn_calibrate.setEnabled(True)

    # ---------- УПРАВЛЕНИЕ ----------
    def set_voltage(self):
        if not self.dac:
            QMessageBox.warning(self, "Ошибка", "STM32 не подключен!")
            return
        try:
            mv = int(self.voltage_input.text())
            resp = self.dac.set_voltage_mv(mv)
            self.log(f"\nУстановлено {mv} мВ: {resp}")
        except Exception as e:
            self.log(f"\nОшибка установки напряжения: {e}")

    def set_code(self):
        if not self.dac:
            QMessageBox.warning(self, "Ошибка", "STM32 не подключен!")
            return
        try:
            code = int(self.code_input.text())
            code = max(0, min(4095, code))
            resp = self.dac.set_code(code)
            self.log(f"\nУстановлен сырой код {code}")
        except Exception as e:
            self.log(f"\nОшибка установки кода: {e}")

    # ---------- ЗАКРЫТИЕ ----------
    def closeEvent(self, event):
        if self.dac:
            self.dac.close()
        if self.dmm:
            self.dmm.close()
        event.accept()

if __name__ == '__main__':
    app = QApplication(sys.argv)
    dlg = CalibrationDialog()
    dlg.show()
    sys.exit(app.exec())
