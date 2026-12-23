# internal_dac/settings_dialog.py
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QLabel, QSlider, QSpinBox, QVBoxLayout,
)


class DacSettingsDialog(QDialog):
    """Выбор напряжения 0…3300 мВ и отправка '$SET,<mv>*CS'."""

    def __init__(self, send_command, current_mv=0, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Настройка ЦАП")
        self._send = send_command

        self.spin = QSpinBox()
        self.spin.setRange(0, 3300)
        self.spin.setSuffix(" мВ")
        self.spin.setSingleStep(10)
        self.spin.setValue(current_mv)

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 3300)
        self.slider.setValue(current_mv)
        self.slider.valueChanged.connect(self.spin.setValue)
        self.spin.valueChanged.connect(self.slider.setValue)

        self.preview = QLabel()
        self.spin.valueChanged.connect(self._update_preview)
        self._update_preview(current_mv)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._apply)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Выходное напряжение ЦАП:"))
        layout.addWidget(self.slider)
        layout.addWidget(self.spin)
        layout.addWidget(self.preview)
        layout.addWidget(buttons)

    def _update_preview(self, mv):
        code = round(mv * 4095 / 3300)
        self.preview.setText(f"Код DHR12R1: {code} (0…4095)")

    def _apply(self):
        self._send(self.spin.value())
        self.accept()