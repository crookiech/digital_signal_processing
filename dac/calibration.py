import time
import json
import math
import os
from pathlib import Path

class DACCalibrator:
    def __init__(self, dac, dmm, log=print, path=None, cancelled=lambda: False):
        self.dac = dac
        self.dmm = dmm
        self.log = log
        self.path = Path(path) if path else Path(__file__).with_name("calibration_data.json")
        self.cancelled = cancelled

    def check_cancelled(self):
        if self.cancelled():
            raise RuntimeError("Калибровка остановлена пользователем.")

    def run(self, codes=None):
        if codes is None:
            codes = [0, 512, 1024, 2048, 3072, 4095]

        self.log("=== Подготовка мультиметра ===")
        try:
            self.dmm.write("CONF:VOLT:DC")
            self.dmm.write("VOLT:DC:RANG:AUTO OFF")
            self.dmm.write("VOLT:DC:RANG 20")
            self.dmm.write("VOLT:DC:NPLC SLOW")
            time.sleep(1)
        except Exception as e:
            raise RuntimeError(f"Не удалось настроить DMM: {e}") from e

        self.log("=== Снятие данных с ЦАП ===")
        measured = []

        for code in codes:
            self.check_cancelled()
            self.log(f"Установка кода: {code}")
            self.dac.set_code(code)
            time.sleep(1.5)
            
            vals = []
            for _ in range(10):
                self.check_cancelled()
                try:
                    raw = self.dmm.query("MEAS:VOLT:DC?")
                    value = float(raw.strip())
                    if math.isfinite(value):
                        vals.append(value)
                except Exception:
                    pass
                time.sleep(0.1)
            
            if not vals:
                raise Exception(f"Ошибка чтения с DMM для кода {code}")
                
            avg_v = sum(vals) / len(vals)
            measured.append(avg_v)
            self.log(f"  -> {avg_v:.6f} В")

        self.log("=== Расчет коэффициентов ===")
        segment_a = []
        segment_b = []
        
        for i in range(len(codes) - 1):
            d1, d2 = codes[i], codes[i+1]
            v1, v2 = measured[i], measured[i+1]
            
            a = (v2 - v1) / (d2 - d1)
            b = v1 - a * d1
            
            segment_a.append(a)
            segment_b.append(b)

        if len(segment_a) != 5 or not all(
                math.isfinite(v) for v in segment_a + segment_b) or any(
                    v <= 0 for v in segment_a):
            raise RuntimeError("Некорректная характеристика ЦАП: проверьте подключение DMM.")
        self.check_cancelled()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as f:
            json.dump({"a": segment_a, "b": segment_b}, f, indent=4)
        os.replace(temporary, self.path)
        self.log(f"Коэффициенты сохранены в {self.path}")

        self.log("=== Отправка на STM32 ===")
        try:
            resp = self.dac.set_calibration(segment_a, segment_b)
            self.log(f"STM32 ответил: {resp}")
        except Exception as e:
            self.log(f"ОШИБКА отправки: {e}")
            raise

        return codes, measured, segment_a, segment_b
