"""Run network configuration and VISA identification outside the GUI thread."""
from PyQt6.QtCore import QThread, pyqtSignal
from ..shared.driver_installers import launch_installer


class OperationWorker(QThread):
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, operation, parent=None):
        super().__init__(parent)
        self.operation = operation

    def run(self):
        try:
            result = self.operation()
        except Exception as exc:
            self.failed.emit(str(exc))
        else:
            self.succeeded.emit(result)


def prepare_lan(configurator, guid, configuration=None, *, prepared_plan=None):
    from scapy.all import conf
    from scapy.arch.windows import get_windows_if_list

    if not conf.use_pcap:
        if launch_installer("npcap-installer.exe"):
            raise RuntimeError(
                "Драйвер Npcap не обнаружен в системе.\n\n"
                "Запущен локальный установщик из папки drivers. "
                "Установите Npcap с WinPcap-совместимостью, затем перезапустите программу."
            )
        raise RuntimeError(
            "Для DHCP требуется Npcap. Установщик не найден в папке drivers.\n"
            "Скачайте и установите Npcap с сайта npcap.com."
        )

    normalize = lambda value: str(value or "").strip("{}").lower()
    interface = next((item for item in get_windows_if_list()
                      if normalize(item.get("guid")) == normalize(guid)), None)
    if interface is None:
        raise RuntimeError("Npcap не видит выбранный Ethernet. Обновите адаптеры.")
        
    if prepared_plan is not None:
        from .network_utils import build_configured_plan, list_adapters
        if prepared_plan["adapter"]["guid"] != guid:
            raise ValueError("Сначала восстановите настройки предыдущего Ethernet.")
        adapters = list_adapters()
        selected = next((item for item in adapters if item["guid"] == guid), None)
        if selected is None:
            raise ValueError("Выбранный Ethernet недоступен.")
        plan = build_configured_plan(selected, adapters, configuration)
        if plan["change"]:
            raise ValueError(
                "Адрес Ethernet изменился. Восстановите настройки и примените IP ПК заново.")
    else:
        plan = (configurator.prepare(guid, configuration) if configuration is not None
                else configurator.prepare(guid))
    plan["capture_interface"] = interface.get("network_name") or rf"\Device\NPF_{guid}"
    return plan


def open_instrument(resource_manager, resource_name, require_ut8805e=False):
    instrument = None
    try:
        instrument = resource_manager.open_resource(resource_name, open_timeout=5000)
        instrument.timeout = 5000
        # USBTMC supplies an end-of-message marker. A newline terminator can
        # leave the rest of that USB message for the next query to consume.
        is_usbtmc = resource_name.upper().startswith("USB") and resource_name.upper().endswith("::INSTR")
        instrument.read_termination = None if is_usbtmc else "\n"
        instrument.write_termination = "\n"
        identity = instrument.query("*IDN?").strip()
        if not identity:
            raise ValueError("Прибор не ответил на *IDN?.")
        # This instrument's firmware reports UT8805 without the E suffix.
        fields = [field.strip().upper() for field in identity.split(",")]
        model = fields[1] if len(fields) > 1 else ""
        if require_ut8805e and model not in {"UT8805", "UT8805E"}:
            raise ValueError(f"По этому адресу найден другой прибор: {identity}")
        # The GUI applies this device's saved profile (or defaults) after
        # identification. Opening a transport must not change its function first.
        return instrument, identity
    except Exception:
        if instrument is not None:
            try:
                instrument.close()
            except Exception:
                pass
        raise
