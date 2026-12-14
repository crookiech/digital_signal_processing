"""Size-limited UTF-8 logs and asynchronous, verified ZIP compression."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Lock
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile


MAX_LOG_BYTES = 500_000_000


class ArchiveQueue:
    def __init__(self):
        self._executor = None
        self._pending = set()
        self._lock = Lock()
        self._errors = SimpleQueue()

    @staticmethod
    def _archive(path):
        destination = path.with_suffix(".zip")
        temporary = destination.with_name(destination.name + f".{uuid4().hex}.tmp")
        try:
            with ZipFile(temporary, "x", compression=ZIP_DEFLATED, compresslevel=6) as archive:
                archive.write(path, arcname=path.name)
            with ZipFile(temporary) as archive:
                if archive.testzip() is not None:
                    raise OSError("Проверка ZIP не пройдена")
            # Windows rename fails if the destination already exists. Never
            # overwrite a previously saved archive, even after an application crash.
            if destination.exists():
                raise FileExistsError(destination)
            temporary.rename(destination)
            path.unlink()
        finally:
            temporary.unlink(missing_ok=True)

    def submit(self, path):
        with self._lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="log-zip")
            future = self._executor.submit(self._archive, Path(path))
            self._pending.add(future)
        future.add_done_callback(lambda completed: self._completed(completed, path))

    def _completed(self, future, path):
        try:
            future.result()
        except Exception as error:
            self._errors.put(f"Не удалось архивировать {path}; исходный TXT сохранён: {error}")
        finally:
            with self._lock:
                self._pending.discard(future)

    def errors(self):
        messages = []
        while True:
            try:
                messages.append(self._errors.get_nowait())
            except Empty:
                return messages

    def advance_shutdown(self):
        with self._lock:
            if self._pending:
                return False
            if self._executor is not None:
                self._executor.shutdown(wait=False)
                self._executor = None
        return True


archives = ArchiveQueue()


class RotatingTextLog:
    """File-like writer. Rotate between complete writes, counting UTF-8 bytes.

    The logical name stays stable so device windows retain ownership of the log
    throughout rotation. Only closed full parts are compressed; the final part
    stays readable as TXT.
    """

    def __init__(self, path, header, *, exclusive=False, max_bytes=None, archive_queue=None):
        self.name = str(path)
        self.header = header
        self.max_bytes = MAX_LOG_BYTES if max_bytes is None else max_bytes
        self.archives = archives if archive_queue is None else archive_queue
        self.part = 1
        self.current_path = Path(path)
        self._stream = None
        self._size = 0
        self._has_rows = False
        self._open(self.current_path, exclusive)

    @property
    def closed(self):
        return self._stream is None or self._stream.closed

    def _open(self, path, exclusive=True):
        if len(self.header.encode("utf-8")) >= self.max_bytes:
            raise ValueError("Заголовок превышает лимит файла")
        stream = open(path, "x" if exclusive else "w", encoding="utf-8", newline="")
        try:
            stream.write(self.header)
            stream.flush()
        except Exception:
            stream.close()
            path.unlink(missing_ok=True)
            raise
        self._stream = stream
        self._size = len(self.header.encode("utf-8"))
        self._has_rows = False
        self.current_path = path

    def rotate(self, header=None):
        """Start the next part, optionally with a changed column schema."""
        old_header = self.header
        old_stream, old_path = self._stream, self.current_path
        base = Path(self.name)
        if header is not None:
            self.header = header
        number = self.part + 1
        candidate = base.with_name(f"{base.stem}_part{number:03d}{base.suffix}")
        while candidate.exists() or candidate.with_suffix(".zip").exists():
            number += 1
            candidate = base.with_name(f"{base.stem}_part{number:03d}{base.suffix}")
        try:
            self._open(candidate)
        except Exception:
            self.header = old_header
            raise
        self.part = number
        old_stream.close()
        self.archives.submit(old_path)

    def write(self, text):
        if self.closed:
            raise ValueError("Запись в закрытый лог")
        size = len(text.encode("utf-8"))
        if len(self.header.encode("utf-8")) + size > self.max_bytes:
            raise ValueError("Одна запись превышает лимит файла")
        if self._has_rows and self._size + size > self.max_bytes:
            self.rotate()
        result = self._stream.write(text)
        self._size += size
        self._has_rows = True
        return result

    def flush(self):
        self._stream.flush()

    def close(self):
        if self._stream is not None:
            self._stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
