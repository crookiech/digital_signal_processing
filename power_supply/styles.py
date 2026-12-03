GLOBAL_QSS = """

QDoubleSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 16px;
}

QDoubleSpinBox::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 16px;
}

QGroupBox {
    font-weight: bold;
    border: 1px solid #c0c0c0;
    border-radius: 6px;
    margin-top: 12px;
    padding-top: 8px;
}

QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    padding: 0 6px;
    left: 10px;
}

QPushButton {
    padding: 6px 16px;
    min-height: 22px;
    background-color: #ffffff;
    border: 1px solid #c0c0c0;
    border-radius: 4px;
    color: #000000;
}

QPushButton:hover {
    background-color: #e0e0e0;
}

QDoubleSpinBox {
    padding: 4px 6px;
    min-height: 22px;
    border-radius: 6px;
}

QComboBox {
    padding: 4px 6px;
    min-height: 22px;
    border-radius: 6px;
}

QPlainTextEdit {
    background-color: #ffffff;
    color: #202020;
    selection-background-color: #2563eb;
    selection-color: #ffffff;
    border: 1px solid #d0d0d0;
    border-radius: 4px;
}
"""

CHANNEL_STYLE_TEMPLATE = """
QGroupBox {{
    border: 2px solid {border};
    border-radius: 6px;
    margin-top: 12px;
    padding-top: 10px;
    font-weight: bold;
}}

QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    padding: 0 6px;
    left: 10px;
    color: {border};
}}
"""

STATUS_STYLE_TEMPLATE = """
QLabel {{
    color: {color};
    background-color: {bg};
    border: 2px solid {border};
    border-radius: 6px;
    padding: 4px 12px;
    font-weight: bold;
}}
"""

CHANNEL_COLORS = {
    "green": "#1b5e20",
    "blue": "#1565c0",
    "orange": "#ff9500",
    "red": "#b71c1c",
}

STATUS_COLORS = {
    "disconnected": {
        "text": "Отключено",
        "color": "#b71c1c", "bg": "#ffebee", "border": "#ef5350",
    },
    "connected": {
        "text": "Подключено",
        "color": "#1b5e20", "bg": "#e8f5e9", "border": "#66bb6a",
    },
}

OPERATING_MODES = {
    "arm": {
        "label": "ARM",
        "v_min": 0.0, "v_max": 5.0,
        "i_min": 0.0, "i_max": 0.02,
    },
    "avr": {
        "label": "AVR",
        "v_min": 0.0, "v_max": 3.3,
        "i_min": 0.0, "i_max": 0.02,
    },
    "free": {
        "label": "Произвольный",
        "v_min": 0.0, "v_max": 30.0,
        "i_min": 0.0, "i_max": 5.0,
    },
}

CH3_VOLTAGES = [1.8, 2.5, 3.3, 5.0]
