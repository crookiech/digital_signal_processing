import json
import os
import threading
import time
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

from scapy.all import ARP, Ether, IP, UDP, conf, get_if_hwaddr, sendp, sniff, srp
from scapy.layers.dhcp import BOOTP, DHCP


class MiniDhcpServer(threading.Thread):
    def __init__(self, interface, pool_start, pool_end, subnet_mask, gateway, server_ip,
                 lease_file=None):
        super().__init__(daemon=True)
        self.interface = interface
        self.pool_start = pool_start
        self.pool_end = pool_end
        self.subnet_mask = subnet_mask
        self.gateway = gateway
        self.server_ip = str(IPv4Address(server_ip))
        self.network = IPv4Network(f"{server_ip}/{subnet_mask}", strict=False)
        self._pool_start = int(IPv4Address(pool_start))
        self._pool_end = int(IPv4Address(pool_end))
        if (self._pool_start > self._pool_end
                or IPv4Address(pool_start) not in self.network
                or IPv4Address(pool_end) not in self.network):
            raise ValueError("Пул DHCP должен находиться в подсети выбранного адаптера.")
        if gateway:
            IPv4Address(gateway)
        self.running = False
        self.error = None
        self.leases = {}
        self._offers = {}
        self._offer_expiry = {}
        self._lease_expiry = {}
        self._lock = threading.RLock()
        self._packet_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._server_mac = None
        self._observed = {}
        self._declined = {}
        self._scan_cursor = self._pool_start
        self.lease_file = Path(lease_file) if lease_file else None
        self._load_leases()

    def _scope(self):
        return [str(self.interface), self.server_ip, self.subnet_mask,
                self.pool_start, self.pool_end]

    def _load_leases(self):
        if self.lease_file is None or not self.lease_file.exists():
            return
        # A corrupt lease database must not silently become an empty pool.
        data = json.loads(self.lease_file.read_text(encoding="utf-8"))
        if data["scope"] != self._scope():
            raise ValueError("База аренд DHCP относится к другой конфигурации Ethernet.")
        now = time.time()
        for mac, record in data["leases"].items():
            address, expiry = record["address"], float(record["expires"])
            if expiry > now:
                if not self._available(address, mac):
                    raise ValueError("В базе DHCP обнаружены конфликтующие адреса.")
                self.leases[mac] = address
                self._lease_expiry[mac] = expiry
        self._declined = {ip: float(expiry) for ip, expiry in
                          data.get("declined", {}).items() if float(expiry) > now}

    def _save_leases(self):
        if self.lease_file is None:
            return
        self.lease_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.lease_file.with_suffix(".tmp")
        data = {"scope": self._scope(), "leases": {
            mac: {"address": address, "expires": self._lease_expiry[mac]}
            for mac, address in self.leases.items()
        }, "declined": self._declined}
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.lease_file)

    def _expire(self):
        now = time.time()
        for mac, expiry in list(self._offer_expiry.items()):
            if expiry <= now:
                self._offers.pop(mac, None)
                self._offer_expiry.pop(mac, None)
        for mac, expiry in list(self._lease_expiry.items()):
            if expiry <= now:
                self.leases.pop(mac, None)
                self._lease_expiry.pop(mac, None)
        for address, expiry in list(self._declined.items()):
            if expiry <= now:
                self._declined.pop(address, None)
        self._observed = {key: expiry for key, expiry in self._observed.items()
                          if expiry > now}

    def _scan_pool(self):
        # Bounded batches keep stop() responsive even with a large pool.
        addresses = []
        for _ in range(min(64, self._pool_end - self._pool_start + 1)):
            address = str(IPv4Address(self._scan_cursor))
            self._scan_cursor = (self._scan_cursor + 1
                                 if self._scan_cursor < self._pool_end else self._pool_start)
            if address not in {self.server_ip, str(self.network.network_address),
                               str(self.network.broadcast_address)}:
                addresses.append(address)
        if addresses:
            sendp(Ether(src=self._server_mac, dst="ff:ff:ff:ff:ff:ff")
                  / ARP(hwsrc=self._server_mac, psrc=self.server_ip, pdst=addresses),
                  iface=self.interface, verbose=False)

    def _conflicts(self, address, client_mac):
        # Probe even a remembered lease: a device may have retained an address
        # issued before this server's database existed.
        if self._stop_event.is_set():
            return True
        # Network waits must not hold the state lock used by GUI snapshots.
        answered, _ = srp(
            Ether(src=self._server_mac, dst="ff:ff:ff:ff:ff:ff")
            / ARP(hwsrc=self._server_mac, psrc="0.0.0.0", pdst=address),
            iface=self.interface, timeout=0.25, retry=0, multi=True, verbose=False)
        with self._lock:
            for _, reply in answered:
                if reply.haslayer(ARP) and reply[ARP].psrc == address:
                    mac = reply[ARP].hwsrc.lower()
                    self._observed[(address, mac)] = time.time() + 30
            return any(ip == address and mac != client_mac
                       for ip, mac in self._observed)

    def _on_ready(self):
        self.running = True

    def run(self):
        capture = None
        try:
            self._server_mac = get_if_hwaddr(self.interface)
            # Keep one capture socket open: restarting capture between timeouts
            # used to leave gaps where a client's DHCP request could be lost.
            capture = conf.L2listen(iface=self.interface,
                                    filter="arp or (udp and (port 67 or 68))")
            next_scan = 0
            while not self._stop_event.is_set():
                if time.monotonic() >= next_scan:
                    self._scan_pool()
                    next_scan = time.monotonic() + 10
                sniff(
                    prn=self.handle_packet,
                    opened_socket=capture,
                    store=False,
                    stop_filter=lambda packet: self._stop_event.is_set(),
                    timeout=1,
                    started_callback=self._on_ready,
                )
                # Scapy может перехватить исключение из обработчика пакета.
                if self.error:
                    break
        except Exception as exc:
            self.error = str(exc)
        finally:
            if capture is not None:
                capture.close()
            self.running = False

    def _available(self, address, client_mac):
        try:
            ip = IPv4Address(address)
        except ValueError:
            return False
        if not self._pool_start <= int(ip) <= self._pool_end:
            return False
        if str(ip) in {self.server_ip, self.gateway}:
            return False
        if ip in {self.network.network_address, self.network.broadcast_address}:
            return False
        with self._lock:
            used = {value for mac, value in self.leases.items() if mac != client_mac}
            used.update(value for mac, value in self._offers.items() if mac != client_mac)
            used.update(self._declined)
            used.update(ip for ip, mac in self._observed if mac != client_mac)
        return str(ip) not in used

    def _reply(self, packet, address, message_type):
        request = packet[BOOTP]
        # Сохраняем идентификатор транзакции и аппаратный адрес клиента.
        if message_type == "nak":
            destination_ip = "255.255.255.255"
            destination_mac = "ff:ff:ff:ff:ff:ff"
        elif request.ciaddr != "0.0.0.0":
            destination_ip = request.ciaddr
            destination_mac = packet[Ether].src
        elif int(request.flags) & 0x8000:
            destination_ip = "255.255.255.255"
            destination_mac = "ff:ff:ff:ff:ff:ff"
        else:
            destination_ip = address
            destination_mac = packet[Ether].src
        options = [
            ("message-type", message_type),
            ("server_id", self.server_ip),
        ]
        if message_type != "nak":
            options.extend([("subnet_mask", self.subnet_mask), ("lease_time", 3600)])
            if self.gateway:
                options.append(("router", self.gateway))
        options.append("end")
        response = (
            Ether(src=self._server_mac, dst=destination_mac)
            / IP(src=self.server_ip, dst=destination_ip)
            / UDP(sport=67, dport=68)
            / BOOTP(
                op=2, htype=request.htype, hlen=request.hlen,
                xid=request.xid, flags=request.flags,
                ciaddr=request.ciaddr if message_type != "nak" else "0.0.0.0",
                yiaddr=address,
                siaddr=self.server_ip, chaddr=request.chaddr,
            )
            / DHCP(options=options)
        )
        sendp(response, iface=self.interface, verbose=False)

    def handle_packet(self, packet):
        with self._packet_lock:
            try:
                with self._lock:
                    self._expire()
                self._handle_packet(packet)
            except Exception as exc:
                self.error = f"Ошибка обработки DHCP: {exc}"
                self._stop_event.set()

    def _handle_packet(self, packet):
        if self._stop_event.is_set():
            return
        if packet.haslayer(ARP):
            arp = packet[ARP]
            try:
                address = IPv4Address(arp.psrc)
            except ValueError:
                return
            if (self._pool_start <= int(address) <= self._pool_end
                    and str(address) != self.server_ip):
                with self._lock:
                    self._observed[(str(address), arp.hwsrc.lower())] = time.time() + 30
            return
        if not all(packet.haslayer(layer) for layer in (Ether, BOOTP, DHCP)):
            return
        request = packet[BOOTP]
        if request.op != 1 or request.giaddr != "0.0.0.0":
            return
        options = {
            opt[0]: opt[1] for opt in packet[DHCP].options
            if isinstance(opt, tuple) and len(opt) > 1
        }
        message_type = options.get("message-type")
        if request.htype != 1 or request.hlen != 6:
            return
        client_mac = ":".join(f"{byte:02x}" for byte in bytes(request.chaddr)[:6])
        now = time.time()
        selected_server = options.get("server_id")
        if selected_server and selected_server != self.server_ip:
            with self._lock:
                self._offers.pop(client_mac, None)
                self._offer_expiry.pop(client_mac, None)
            return
        if message_type == 1:  # DISCOVER
            with self._lock:
                address = self.leases.get(client_mac) or self._offers.get(client_mac)
            if (not address or not self._available(address, client_mac)
                    or self._conflicts(address, client_mac)):
                address = next(
                    (str(IPv4Address(ip))
                     for ip in range(self._pool_start, self._pool_end + 1)
                     if not self._stop_event.is_set()
                     and self._available(str(IPv4Address(ip)), client_mac)
                     and not self._conflicts(str(IPv4Address(ip)), client_mac)),
                    None,
                )
            if address and not self._stop_event.is_set():
                with self._lock:
                    self._offers[client_mac] = address
                    self._offer_expiry[client_mac] = time.time() + 60
                self._reply(packet, address, "offer")
                print(f"DHCP OFFER: {client_mac} -> {address}")
        elif message_type == 3:  # REQUEST, включая продление аренды
            address = options.get("requested_addr")
            if not address and request.ciaddr != "0.0.0.0":
                address = request.ciaddr
            if (address and self._available(address, client_mac)
                    and not self._conflicts(address, client_mac)):
                if self._stop_event.is_set():
                    return
                with self._lock:
                    self.leases[client_mac] = address
                    self._lease_expiry[client_mac] = time.time() + 3600
                    # Commit before ACK so a restart cannot reassign an
                    # address already confirmed to a client.
                    self._save_leases()
                    self._offers.pop(client_mac, None)
                    self._offer_expiry.pop(client_mac, None)
                self._reply(packet, address, "ack")
                print(f"DHCP ACK: {client_mac} -> {address}")
            elif address:
                # Ask a client retaining an invalid/duplicate address to
                # restart discovery instead of silently waiting.
                self._reply(packet, "0.0.0.0", "nak")
        elif message_type == 4:  # DECLINE: quarantine a reported conflict.
            address = options.get("requested_addr")
            with self._lock:
                if address and address in (
                        self._offers.get(client_mac), self.leases.get(client_mac)):
                    self._declined[address] = now + 600
                    self._offers.pop(client_mac, None)
                    self._offer_expiry.pop(client_mac, None)
                    if self.leases.get(client_mac) == address:
                        self.leases.pop(client_mac, None)
                        self._lease_expiry.pop(client_mac, None)
                    self._save_leases()
        elif message_type == 7:
            with self._lock:
                if self.leases.get(client_mac) == request.ciaddr:
                    self.leases.pop(client_mac, None)
                    self._lease_expiry.pop(client_mac, None)
                    self._offers.pop(client_mac, None)
                    self._offer_expiry.pop(client_mac, None)
                    self._save_leases()

    def get_leases(self):
        with self._lock:
            self._expire()
            return dict(self.leases)

    def get_observed_addresses(self):
        with self._lock:
            self._expire()
            return {ip for ip, _ in self._observed}

    def stop(self):
        self._stop_event.set()
        if self.is_alive():
            self.join(timeout=3)
