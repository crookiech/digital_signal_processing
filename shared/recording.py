"""One recording session across the instrument windows owned by the application."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re

from PyQt6.QtCore import QObject, pyqtSignal


CATEGORY_FOLDERS = ("Мультиметр", "АЦП-ЦАП", "Внутренний ЦАП", "Источник питания")


def open_measurement_log(path, *, exclusive=False):
    """Create the same UTF-8 text log for individual and shared recording."""
    stream = open(path, "x" if exclusive else "w", encoding="utf-8")
    try:
        stream.write(f"{'№':>6} | {'Время':^15} | {'Значение':^20} | {'Ед. изм.':^10}\n")
        stream.write("-" * 61 + "\n")
        stream.flush()
    except Exception:
        stream.close()
        if exclusive:
            Path(path).unlink()
        raise
    return stream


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

    def __init__(self, parent=None):
        super().__init__(parent)
        self.path = None
        self._members = {}
        self._transitioning = False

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

    def start(self, windows, directory):
        if self.active:
            raise RuntimeError("Общая запись уже запущена.")
        windows = self.eligible(windows)
        if not windows:
            raise ValueError("Нет подключённых приборов для начала общей записи.")

        # Prepare every file before stopping any existing individual recording.
        path, prepared = self._prepare(windows, directory)
        self.path = path
        replaced = []
        errors = []
        self._transitioning = True
        try:
            for window, stream in prepared.items():
                try:
                    if not connected(window):
                        raise RuntimeError("Прибор отключился до начала записи.")
                    if stream is not None:
                        if window.is_logging_to_file:
                            window.stop_file_logging()
                            replaced.append(device_label(window))
                        window.start_file_logging(stream.name, prepared_file=stream)
                    self._members[window] = stream
                    window.state_changed.connect(self._refresh)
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
        self.changed.emit()
        return RecordingResult(
            path, tuple(replaced), tuple(errors), self.writers,
            sum(stream is None for stream in self._members.values()),
        )

    def _detach(self, window):
        stream = self._members.pop(window)
        window.state_changed.disconnect(self._refresh)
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
        self.changed.emit()
        return tuple(errors)
