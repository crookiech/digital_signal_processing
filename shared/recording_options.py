"""Measurement cadence is chosen before any current recording is changed."""

from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel, QVBoxLayout,
)


class RecordingOptionsDialog(QDialog):
    def __init__(self, parent=None, *, count=0, interval_ms=1000):
        super().__init__(parent)
        self.setWindowTitle("Скорость общей записи")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        explanation = QLabel(
            f"Приборов в сеансе: {count}\n"
            "Выберите общий интервал опроса и строк в сводном файле."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        form = QFormLayout()
        self.interval = QDoubleSpinBox()
        self.interval.setDecimals(3)
        self.interval.setRange(0.01, 3600)
        self.interval.setSingleStep(0.1)
        self.interval.setSuffix(" с")
        self.interval.setValue(interval_ms / 1000)
        form.addRow("Интервал:", self.interval)
        layout.addLayout(form)
        note = QLabel(
            "Фактический опрос может быть медленнее из-за скорости прибора.\n"
            "Для ЦАП интервал задаёт частоту сохранения доступных данных; "
            "скорость передачи прошивки не меняется.\n"
            "До нового результата используется последнее доступное значение. "
            "При отсутствии данных записывается 0."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Продолжить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @classmethod
    def choose(cls, parent, *, count, interval_ms=1000):
        dialog = cls(parent, count=count, interval_ms=interval_ms)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return round(dialog.interval.value() * 1000)
        return None
