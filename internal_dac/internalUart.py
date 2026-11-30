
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
    def enabled(self):
        return bool(self.cr & 1)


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
        raise ValueError(f"контрольная сумма: ожидалась {actual:02X}, пришла {expected:02X}")
    parts = body.split(",")
    if len(parts) != 5 or parts[0] != "DAC":
        raise ValueError("неизвестный формат кадра")
    try:
        return DacFrame(int(parts[1]), int(parts[2]), int(parts[3], 16), int(parts[4], 16))
    except ValueError:
        raise ValueError("не читаются поля кадра") from None
