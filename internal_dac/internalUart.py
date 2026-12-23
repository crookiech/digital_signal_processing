# internalUart.py
from dataclasses import dataclass

VREF = 3.3
DAC_MAX = 4095


@dataclass(frozen=True)
class DacFrame:
    dhr: int      # DHR12R1: заданное значение
    dor: int      # DOR1: значение на выходе ЦАП
    cr: int
    sr: int

    @property
    def voltage(self):
        return self.dor / DAC_MAX * VREF

    @property
    def target_voltage(self):
        """Напряжение, соответствующее заданному коду DHR12R1."""
        return self.dhr / DAC_MAX * VREF

    @property
    def enabled(self):
        return bool(self.cr & 1)

    @property
    def dma_enabled(self):
        return bool(self.cr & (1 << 12))

    @property
    def trigger_enabled(self):
        return bool(self.cr & (1 << 2))

    @property
    def trigger_selected(self):
        return (self.cr >> 3) & 0x7

    @property
    def dma_underrun(self):
        return bool(self.sr & (1 << 13))

    @property
    def calibration_busy(self):
        return bool(self.sr & 2)

    def describe(self):
        """Человекочитаемое описание всех полей — для панели на экране."""
        trig = ["TIM6 TRGO", "TIM8 TRGO", "TIM7 TRGO", "TIM5 TRGO",
        "TIM2 TRGO", "TIM4 TRGO", "EXTI9", "SWTRIG"][self.trigger_selected]
        return {
            "Задано (DHR12R1)": f"{self.dhr}  ({self.target_voltage:.3f} В)",
            "На выходе (DOR1)": f"{self.dor}  ({self.voltage:.3f} В)",
            "CR": f"0x{self.cr:04X}",
            "Канал 1": "включён" if self.enabled else "выключен",
            "DMA": "включён" if self.dma_enabled else "выключен",
            "Триггер": f"{'включён' if self.trigger_enabled else 'выключен'} ({trig})",
            "SR": f"0x{self.sr:04X}",
            "DMA underrun": "да" if self.dma_underrun else "нет",
        }


def parse_frame(line):
    """Возвращает DacFrame или бросает ValueError с понятным описанием."""
    line = line.strip()
    if not line.startswith("$") or "*" not in line:
        raise ValueError("нет '$' или '*'")
    body, _, tail = line[1:].partition("*")
    try:
        expected = int(tail, 16)
    except ValueError:
        raise ValueError("не читается контрольная сумма") from None
    actual = 0
    for char in body.encode("ascii", errors="replace"):
        actual ^= char
    if actual != expected:
        raise ValueError(
            f"контрольная сумма: ожидалась {actual:02X}, пришла {expected:02X}"
        )
    parts = body.split(",")
    if len(parts) != 5 or parts[0] != "DAC":
        raise ValueError("неизвестный формат кадра")
    try:
        return DacFrame(
            int(parts[1]), int(parts[2]), int(parts[3], 16), int(parts[4], 16)
        )
    except ValueError:
        raise ValueError("не читаются поля кадра") from None