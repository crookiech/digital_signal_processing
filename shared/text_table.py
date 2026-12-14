"""Readable text tables with compact headers and lossless numeric cells."""

import re
from .log_files import RotatingTextLog


class TableLayout:
    def __init__(self, columns, widths=None):
        self.columns = tuple(columns)
        labels = [self._labels(column) for column in self.columns]
        self.top = ("Время", *(device for device, _ in labels))
        self.bottom = ("", *(quantity for _, quantity in labels))
        self.widths = tuple(
            max(8 if index == 0 else 12, len(top), len(bottom),
                widths[index] if widths is not None else 0)
            for index, (top, bottom) in enumerate(zip(self.top, self.bottom))
        )

    @staticmethod
    def _labels(column):
        parts = column.split(" · ")
        device = parts[0].replace("Источник питания", "ИП").replace("Внутренний ЦАП", "Внутр. ЦАП")
        quantity = re.sub(r"\s*\([^)]*\)", "", " ".join(parts[1:])).strip()
        if not quantity:
            quantity = "нет устройств"
        return device, quantity

    def _line(self, values, *, centered=False):
        if len(values) != len(self.widths):
            raise ValueError("Число значений не совпадает с числом столбцов")
        return "| " + " | ".join(
            str(value).center(width) if centered else str(value).rjust(width)
            for value, width in zip(values, self.widths)
        ) + " |\n"

    @property
    def header(self):
        border = "+" + "+".join("-" * (width + 2) for width in self.widths) + "+\n"
        return border + self._line(self.top, centered=True) + self._line(
            self.bottom, centered=True) + border

    def fit(self, stamp, values):
        cells = (stamp, *values)
        if len(cells) != len(self.widths):
            raise ValueError("Число значений не совпадает с числом столбцов")
        widths = tuple(max(width, len(str(value))) for width, value in zip(self.widths, cells))
        return self if widths == self.widths else TableLayout(self.columns, widths)

    def row(self, stamp, values):
        return self._line((stamp, *values))


class AlignedTextLog(RotatingTextLog):
    def __init__(self, path, columns, **kwargs):
        self.layout = TableLayout(columns)
        super().__init__(path, self.layout.header, **kwargs)

    def set_columns(self, columns):
        layout = TableLayout(columns)
        self.rotate(layout.header)
        self.layout = layout

    def write_row(self, stamp, values):
        layout = self.layout.fit(stamp, values)
        if layout is not self.layout:
            # Keep all significant digits. If a number needs more space, the
            # next part has wider columns rather than truncating the value.
            self.rotate(layout.header)
            self.layout = layout
        self.write(self.layout.row(stamp, values))
