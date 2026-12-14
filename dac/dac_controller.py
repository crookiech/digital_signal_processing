import time
import math
import serial
import serial.tools.list_ports

class DACController:
    def __init__(self, port, baudrate=115200):
        # Открываем порт
        self.ser = serial.Serial(port, baudrate, timeout=2, write_timeout=2)
        self.recording_voltage = None
        self.recording_voltage_source = "нет данных"
        try:
            time.sleep(1.5) # Даем STM32 перезагрузиться при открытии порта
            self.ser.reset_input_buffer()
        except Exception:
            self.ser.close()
            raise

    def set_code(self, code):
        """Отправляет сырой код (0-4095) для калибровки"""
        code = max(0, min(4095, int(code)))
        self.recording_voltage = None
        self.ser.write(f"D={code}\n".encode("ascii"))
        resp = self.ser.readline().decode("ascii", errors="ignore").strip()
        if not resp.startswith("OK"):
            self.recording_voltage = None
            raise RuntimeError(f"STM32 не ответил на D={code}. Ответ: '{resp}'")
        self.recording_voltage = code / 4095 * 3.3
        self.recording_voltage_source = "расчёт по коду, Vref=3.3 В"
        return code

    def set_calibration(self, a_list, b_list):
        """Отправляет 5 коэффициентов a и 5 коэффициентов b на STM32"""
        if len(a_list) != 5 or len(b_list) != 5 or not all(
                math.isfinite(v) for v in [*a_list, *b_list]) or any(
                    v <= 0 for v in a_list):
            raise ValueError("Требуются пять положительных a и пять конечных b.")
        a_str = ",".join([f"{val:.8f}" for val in a_list])
        b_str = ",".join([f"{val:.6f}" for val in b_list])
        cmd = f"C={a_str},{b_str}\n"
        
        self.ser.write(cmd.encode('ascii'))
        resp = self.ser.readline().decode("ascii", errors="ignore").strip()
        if "OK CALIBRATED" not in resp:
            raise RuntimeError(f"STM32 не принял калибровку. Ответ: '{resp}'")
        return resp

    def set_voltage_mv(self, mv):
        """Отправляет напряжение в милливольтах (например, 1500 для 1.5В)"""
        cmd = f"V={int(mv)}\n"
        self.recording_voltage = None
        self.ser.write(cmd.encode('ascii'))
        resp = self.ser.readline().decode("ascii", errors="ignore").strip()
        if not resp.startswith("OK"):
            self.recording_voltage = None
            raise RuntimeError(f"STM32 не подтвердил напряжение. Ответ: '{resp}'")
        self.recording_voltage = int(mv) / 1000
        self.recording_voltage_source = "подтверждённое задание"
        return resp

    def close(self):
        self.recording_voltage = None
        if self.ser and self.ser.is_open:
            self.ser.close()

def list_com_ports():
    """Возвращает список доступных COM-портов"""
    return [p.device for p in serial.tools.list_ports.comports()]
