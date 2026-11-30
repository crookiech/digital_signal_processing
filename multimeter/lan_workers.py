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


def prepare_lan(configurator, guid, configuration=None):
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
        
    plan = (configurator.prepare(guid, configuration) if configuration is not None
            else configurator.prepare(guid))
    plan["capture_interface"] = interface.get("network_name") or rf"\Device\NPF_{guid}"
    return plan


def open_instrument(resource_manager, resource_name, require_ut8805e=False):
    instrument = None
    try:
        instrument = resource_manager.open_resource(
            resource_name,
            open_timeout=5000,
        )
        instrument.timeout = 5000

        is_serial = resource_name.upper().startswith("ASRL")
        is_usbtmc = (
            resource_name.upper().startswith("USB")
            and resource_name.upper().endswith("::INSTR")
        )

        if is_serial:
            instrument.baud_rate = 9600  # Сверьте со скоростью в настройках прибора
            instrument.data_bits = 8
            instrument.parity = Parity.none
            instrument.stop_bits = StopBits.one
            instrument.flow_control = ControlFlow.none
            instrument.read_termination = "\n"
            instrument.write_termination = "\n"
        else:
            # USBTMC использует маркер конца сообщения; лишний read terminator
            # может помешать чтению ответа.
            instrument.read_termination = None if is_usbtmc else "\n"
            instrument.write_termination = "\n"

        identity = instrument.query("*IDN?").strip()
        if not identity:
            raise ValueError("Прибор не ответил на *IDN?.")

        fields = [field.strip().upper() for field in identity.split(",")]
        model = fields[1] if len(fields) > 1 else ""
        if require_ut8805e and model not in {"UT8805", "UT8805E"}:
            raise ValueError(f"По этому адресу найден другой прибор: {identity}")

        return instrument, identity

    except Exception:
        if instrument is not None:
            try:
                instrument.close()
            except Exception:
                pass
        raise