"""One recording session across the instrument windows owned by the application."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import math
import re

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from .log_files import RotatingTextLog, archives
from .text_table import AlignedTextLog


CATEGORY_FOLDERS = ("Мультиметр", "АЦП-ЦАП", "Внутренний ЦАП", "Источник питания")


def open_measurement_log(path, *, exclusive=False):
    """Create the same UTF-8 text log for individual and shared recording."""
    header = f"{'№':>6} | {'Время':^15} | {'Значение':^20} | {'Ед. изм.':^10}\n"
    return RotatingTextLog(path, header + "-" * 61 + "\n", exclusive=exclusive)


def connected(window):
    return bool(getattr(window, "is_connected", getattr(window, "_connected", False)))


def device_label(window):
    device = getattr(window, "bound_device", None)
    name = device.name if device is not None else window.windowTitle()
    identity = getattr(window, "identity", "").split(",")
    serial = identity[2].strip() if len(identity) > 2 else ""
    return f"{name} · S/N: {serial}" if serial else name


def filename_component(value):
    # Prefixes below also prevent Windows device names such as CON or NUL.
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value)).strip(" .")[:100] or "прибор"


@dataclass(frozen=True)
class RecordingResult:
    path: Path
    replaced: tuple[str, ...]
    errors: tuple[str, ...]
    writers: int
    pollers: int


class RecordingCoordinator(QObject):
    changed = pyqtSignal()
    error = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.path = None
        self._members = {}
        self._transitioning = False
        self.interval_ms = 1000
        self._combined = None
        self._snapshot = ()
        self._schema = ()
        self._category_logs = {}
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._sample)
        # Also report failures of archives from individual recordings, when
        # there is no active global session.
        self.archive_timer = QTimer(self)
        self.archive_timer.setInterval(1000)
        self.archive_timer.timeout.connect(self._archive_errors)
        self.archive_timer.start()

    @property
    def active(self):
        return bool(self._members)

    @property
    def writers(self):
        return sum(stream is not None for stream in self._members.values())

    @staticmethod
    def eligible(windows):
        # Take a fixed snapshot; do not enroll later connections.
        return tuple(dict.fromkeys(
            window for window in windows
            if window is not None and connected(window)
            and callable(getattr(window, "start_recording_polling", None))
        ))

    def _prepare(self, windows, directory):
        base = Path(directory)
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        stem = f"Запись_{stamp}"
        number = 1
        while True:
            path = base / (stem if number == 1 else f"{stem}_{number}")
            try:
                path.mkdir()
                break
            except FileExistsError:
                number += 1
        folders = []
        files = []
        prepared = {}
        try:
            for name in CATEGORY_FOLDERS:
                folder = path / name
                folder.mkdir()
                folders.append(folder)
            for window in windows:
                if not callable(getattr(window, "start_file_logging", None)):
                    prepared[window] = None
                    continue
                function = window.current_func
                quantity = "U" if "VOLT" in function else "I" if "CURR" in function else "R"
                identifier = filename_component(window.get_device_id())
                stem = f"{stamp}_{quantity}_{identifier}"
                filename = path / CATEGORY_FOLDERS[0] / f"{stem}.txt"
                suffix = 2
                while filename.exists():
                    filename = filename.with_name(f"{stem}_{suffix}.txt")
                    suffix += 1
                stream = open_measurement_log(filename, exclusive=True)
                files.append(filename)
                prepared[window] = stream
        except Exception:
            # All of these paths were created above for this attempt. Do not
            # touch existing recordings or recursively remove user directories.
            for stream in prepared.values():
                if stream is not None:
                    stream.close()
            for filename in files:
                filename.unlink()
            for folder in reversed(folders):
                folder.rmdir()
            path.rmdir()
            raise
        return path, prepared

    def start(self, windows, directory, *, interval_ms=None):
        if self.active:
            raise RuntimeError("Общая запись уже запущена.")
        windows = self.eligible(windows)
        if not windows:
            raise ValueError("Нет подключённых приборов для начала общей записи.")
        if interval_ms is not None and not 10 <= interval_ms <= 3_600_000:
            raise ValueError("Интервал должен быть от 0,01 до 3600 секунд.")

        # Prepare every file before stopping any existing individual recording.
        path, prepared = self._prepare(windows, directory)
        self._snapshot = self._ordered(windows)
        self._schema = self._columns()
        created = []
        try:
            self._combined = AlignedTextLog(
                path / "Общий.txt", self._schema, exclusive=True)
            created.append(self._combined)
            self._category_logs = {}
            for kind, window, title in self._snapshot:
                # Individual multimeter files use the existing device writer.
                # Separate power-supply logs remain deferred.
                if kind in ("converter", "internal_dac"):
                    category = CATEGORY_FOLDERS[1 if kind == "converter" else 2]
                    stream = AlignedTextLog(
                        path / category / f"{filename_component(title)}.txt",
                        self._device_columns(window, title), exclusive=True)
                    self._category_logs[window] = stream
                    created.append(stream)
        except Exception:
            for stream in [*created, *(s for s in prepared.values() if s is not None)]:
                stream.close()
                Path(stream.name).unlink(missing_ok=True)
            self._combined = None
            self._category_logs = {}
            for folder in path.iterdir():
                if folder.is_dir():
                    folder.rmdir()
            path.rmdir()
            raise
        self.path = path
        if interval_ms is not None:
            self.interval_ms = interval_ms
        replaced = []
        errors = []
        self._transitioning = True
        try:
            for window, stream in prepared.items():
                try:
                    if not connected(window):
                        raise RuntimeError("Прибор отключился до начала записи.")
                    if interval_ms is not None:
                        configure = getattr(window, "set_recording_interval", None)
                        if callable(configure):
                            configure(interval_ms)
                    if stream is not None:
                        if window.is_logging_to_file:
                            window.stop_file_logging()
                            replaced.append(device_label(window))
                        window.start_file_logging(stream.name, prepared_file=stream)
                    self._members[window] = stream
                    signal = getattr(window, "state_changed", None)
                    if signal is not None:
                        signal.connect(self._refresh)
                    window.start_recording_polling()
                except Exception as error:
                    if window in self._members:
                        self._detach(window)
                    if stream is not None:
                        if getattr(window, "log_file", None) is stream:
                            window.stop_file_logging()
                        elif not stream.closed:
                            stream.close()
                    errors.append(f"{device_label(window)}: {error}")
        finally:
            self._transitioning = False
        self._refresh()
        if self.active:
            self.timer.start(self.interval_ms)
            self._sample()
        else:
            self._close_summary()
        self.changed.emit()
        return RecordingResult(
            path, tuple(replaced), tuple(errors), self.writers,
            sum(stream is None for stream in self._members.values()),
        )

    def _detach(self, window):
        stream = self._members.pop(window)
        signal = getattr(window, "state_changed", None)
        if signal is not None:
            signal.disconnect(self._refresh)
        return stream

    def _refresh(self, *_):
        if self._transitioning:
            return
        removed = False
        self._transitioning = True
        try:
            for window, stream in list(self._members.items()):
                owns_file = (
                    stream is not None
                    and getattr(window, "log_file", None) is stream
                    and window.is_logging_to_file
                )
                if not connected(window) or (stream is not None and not owns_file):
                    self._detach(window)
                    if owns_file:
                        window.stop_file_logging()
                    removed = True
        finally:
            self._transitioning = False
        if removed:
            if not self.active:
                self._close_summary()
            self.changed.emit()

    def stop(self):
        """Close only files still owned by this session; leave polling running."""
        errors = []
        self._transitioning = True
        try:
            for window in list(self._members):
                stream = self._detach(window)
                if stream is not None and getattr(window, "log_file", None) is stream:
                    try:
                        window.stop_file_logging()
                    except Exception as error:
                        errors.append(f"{device_label(window)}: {error}")
        finally:
            self._transitioning = False
        errors.extend(self._close_summary())
        self.changed.emit()
        return tuple(errors)

    @staticmethod
    def _kind(window):
        return getattr(window, "recording_kind", "multimeter")

    def _ordered(self, windows):
        result = []
        prefixes = (("multimeter", "Мультиметр"), ("power_supply", "Источник питания"),
                    ("converter", "АЦП/ЦАП"), ("internal_dac", "Внутренний ЦАП"))
        for kind, prefix in prefixes:
            group = [window for window in windows if self._kind(window) == kind]
            used = set()
            for index, window in enumerate(group, 1):
                device = getattr(window, "bound_device", None)
                name = device.name if device is not None else ""
                title = name if re.fullmatch(re.escape(prefix) + r" \d+", name) else f"{prefix} {index}"
                while title in used:
                    index += 1
                    title = f"{prefix} {index}"
                used.add(title)
                result.append((kind, window, title))
        return tuple(result)

    @staticmethod
    def _device_columns(window, title):
        method = getattr(window, "recording_columns", None)
        if callable(method):
            return tuple(f"{title} · {suffix}" for suffix in method())
        # Compatibility with third-party multimeter windows.
        return (f"{title} · {window.unit_label.text()}",)

    def _columns(self):
        columns = []
        # Keep category groups present even if there is no connected device.
        for kind, placeholder in (
            ("multimeter", ("Мультиметр · нет устройств",)),
            ("power_supply", tuple(f"Источник питания · CH{ch} · {q}"
                                   for ch in (1, 2, 3) for q in ("U, В", "I, А"))),
            ("converter", ("АЦП/ЦАП · U, В (нет устройств)",)),
            ("internal_dac", ("Внутренний ЦАП · U, В (нет устройств)",)),
        ):
            group = [self._device_columns(window, title)
                     for device_kind, window, title in self._snapshot if device_kind == kind]
            columns.extend(suffix for labels in group for suffix in labels)
            if not group:
                columns.extend(placeholder)
        return tuple(columns)

    @staticmethod
    def _number(value):
        if value is None:
            return "0"
        value = float(value)
        return format(value, ".12g") if math.isfinite(value) else "0"

    def _values(self, window, count):
        if window not in self._members or not connected(window):
            return ["0"] * count
        method = getattr(window, "recording_values", None)
        values = tuple(method()) if callable(method) else ()
        return [self._number(values[index]) if index < len(values) else "0"
                for index in range(count)]

    def _sample(self):
        if not self.active or self._combined is None:
            return
        self._refresh()
        if not self.active:
            return
        try:
            schema = self._columns()
            if schema != self._schema:
                # Never place amperes under a volts header after a function
                # change. A new part has its own correct header.
                self._combined.set_columns(schema)
                self._schema = schema
            stamp = datetime.now().strftime("%H:%M:%S")
            values = []
            for kind, placeholder_count in (
                    ("multimeter", 1), ("power_supply", 6),
                    ("converter", 1), ("internal_dac", 1)):
                group = [(window, title) for device_kind, window, title in self._snapshot
                         if device_kind == kind]
                if not group:
                    values.extend(["0"] * placeholder_count)
                for window, title in group:
                    readings = self._values(window, len(self._device_columns(window, title)))
                    values.extend(readings)
                    category_log = self._category_logs.get(window)
                    if category_log is not None:
                        category_log.write_row(stamp, readings)
                        category_log.flush()
            self._combined.write_row(stamp, values)
            self._combined.flush()
        except Exception as error:
            errors = self.stop()
            self.error.emit("Общая запись остановлена: " + str(error)
                            + ("\n" + "\n".join(errors) if errors else ""))

    def _close_summary(self):
        self.timer.stop()
        errors = []
        for stream in [self._combined, *self._category_logs.values()]:
            if stream is not None:
                try:
                    stream.close()
                except Exception as error:
                    errors.append(f"{stream.name}: {error}")
        self._combined = None
        self._category_logs = {}
        return errors

    def _archive_errors(self):
        for message in archives.errors():
            self.error.emit(message)

    def advance_shutdown(self):
        ready = archives.advance_shutdown()
        self._archive_errors()
        if ready:
            self.archive_timer.stop()
        return ready
