import logging
import os
import ipaddress
import time
import socket
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any, Callable, cast
from urllib.parse import urlparse
from zeroconf import ServiceBrowser, Zeroconf
from app.core import status
from app.core.constants import (
    DISCOVERY_REFRESH_INTERVAL_SECONDS,
    DISCOVERY_REFRESH_TIMEOUT_SECONDS,
    DISCOVERY_SCAN_TIMEOUT_SECONDS,
    HTTP_GET_TIMEOUT_SECONDS,
)


logger = logging.getLogger(__name__)

# Identity enrichment has a single wall-clock budget, not one timeout per speaker.
# A process-wide limit also bounds outstanding requests after a timed-out scan.
_IDENTITY_MAX_WORKERS = 8
_IDENTITY_MAX_READS = 64
_IDENTITY_LOOKUP_BUDGET_SECONDS = float(HTTP_GET_TIMEOUT_SECONDS)
_identity_slots = threading.BoundedSemaphore(_IDENTITY_MAX_WORKERS)
_SERVICE_INFO_TIMEOUT_MS = 1000
_SERVICE_SUFFIX = "._soundtouch._tcp.local."


class SoundTouchListener:
    def __init__(self) -> None:
        self.devices: list[dict[str, str]] = []
        self._lock = threading.Lock()

    def remove_service(self, zeroconf: Zeroconf, type: str, name: str) -> None:
        clean_name = name.removesuffix(_SERVICE_SUFFIX)
        with self._lock:
            self.devices[:] = [d for d in self.devices if d["name"] != clean_name]

    def _read_service(self, zeroconf: Zeroconf, type: str, name: str) -> list[dict[str, str]]:
        info = zeroconf.get_service_info(type, name, timeout=_SERVICE_INFO_TIMEOUT_MS)
        if info is None:
            return []
        clean_name = name.removesuffix(_SERVICE_SUFFIX)
        # SoundTouch HTTP control currently uses IPv4. Ignore IPv6-only services.
        return [
            {"name": clean_name, "ip": socket.inet_ntoa(address)}
            for address in info.addresses
            if len(address) == 4
        ]

    def add_service(self, zeroconf: Zeroconf, type: str, name: str) -> None:
        devices = self._read_service(zeroconf, type, name)
        with self._lock:
            for device in devices:
                if device not in self.devices:
                    self.devices.append(device)

    def update_service(self, zeroconf: Zeroconf, type: str, name: str) -> None:
        devices = self._read_service(zeroconf, type, name)
        if not devices:
            return
        clean_name = name.removesuffix(_SERVICE_SUFFIX)
        with self._lock:
            self.devices[:] = [d for d in self.devices if d["name"] != clean_name]
            self.devices.extend(devices)


def _read_device_id(ip: str) -> str:
    slots = _identity_slots
    if not slots.acquire(blocking=False):
        return ""
    try:
        return status.get_device_id(ip) or ""
    except Exception as exc:
        # One malformed/offline speaker must not discard all other discoveries.
        logger.warning("Unable to identify speaker at %s: %s", ip, exc)
        return ""
    finally:
        slots.release()


def _with_device_ids(devices: list[dict[str, str]]) -> list[dict[str, str]]:
    ips = list(dict.fromkeys(device["ip"] for device in devices))
    if not ips:
        return []
    if len(ips) > _IDENTITY_MAX_READS:
        logger.warning("Identity lookup limited to %s discovered endpoints.", _IDENTITY_MAX_READS)
    executor = ThreadPoolExecutor(max_workers=_IDENTITY_MAX_WORKERS)
    futures = {
        executor.submit(_read_device_id, ip): ip for ip in ips[:_IDENTITY_MAX_READS]
    }
    identities: dict[str, str] = {}
    try:
        completed, _pending = wait(futures, timeout=_IDENTITY_LOOKUP_BUDGET_SECONDS)
        for future in completed:
            identities[futures[future]] = future.result()
    finally:
        # Do not wait once per queued/offline speaker. Unfinished results cannot
        # mutate this scan's snapshot, and the global semaphore bounds live reads.
        executor.shutdown(wait=False, cancel_futures=True)
    return [
        {"name": device["name"], "ip": device["ip"],
         "device_id": identities.get(device["ip"], "")}
        for device in devices
    ]



def configured_speaker_ips(value: str) -> list[str]:
    """Only explicit RFC1918 IPv4 endpoints, never names, URLs or public hosts."""
    if not value.strip():
        return []
    parts = value.split(",")
    if len(parts) > 8 or len(value) > 256:
        raise ValueError("WISP_SPEAKER_IPS accepts at most eight private IPv4 addresses")
    networks = tuple(ipaddress.ip_network(net) for net in
                     ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
    result = []
    for part in parts:
        address = ipaddress.IPv4Address(part.strip())
        if not any(address in network for network in networks):
            raise ValueError("WISP_SPEAKER_IPS requires private LAN IPv4 addresses")
        if str(address) not in result:
            result.append(str(address))
    return result


def _read_configured_device(ip: str) -> dict[str, str] | None:
    if not _identity_slots.acquire(blocking=False):
        return None
    try:
        return status.get_device_info(ip)
    except Exception:
        logger.warning("Configured speaker identity read failed")
        return None
    finally:
        _identity_slots.release()


def _configured_devices(ips: list[str]) -> list[dict[str, str]]:
    if not ips:
        return []
    executor = ThreadPoolExecutor(max_workers=len(ips))
    futures = [executor.submit(_read_configured_device, ip) for ip in ips]
    try:
        completed, _pending = wait(futures, timeout=_IDENTITY_LOOKUP_BUDGET_SECONDS)
        return [device for future in completed if (device := future.result()) is not None]
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _is_private_ipv4(ip: str) -> bool:
    """Return True for private RFC1918 LAN IPv4 addresses only."""
    try:
        address = ipaddress.IPv4Address(ip.strip())
    except (ipaddress.AddressValueError, AttributeError):
        return False
    networks = (
        ipaddress.IPv4Network("10.0.0.0/8"),
        ipaddress.IPv4Network("172.16.0.0/12"),
        ipaddress.IPv4Network("192.168.0.0/16"),
    )
    return any(address in network for network in networks)


def discover_ssdp_ips(timeout: float = 2.0) -> set[str]:
    """Fallback UPnP/SSDP M-SEARCH probe returning candidate private LAN IPs."""
    if timeout <= 0:
        return set()
    query = (
        "M-SEARCH * HTTP/1.1\r\n"
        "HOST: 239.255.255.250:1900\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 2\r\n"
        "ST: urn:schemas-upnp-org:device:MediaRenderer:1\r\n"
        "\r\n"
    ).encode("ascii")
    ips: set[str] = set()
    sock: socket.socket | None = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.settimeout(min(0.5, timeout))
        sock.sendto(query, ("239.255.255.250", 1900))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
            except TimeoutError:
                break
            except socket.timeout:
                break
            host = ""
            for line in data.decode("utf-8", errors="ignore").splitlines():
                if line.lower().startswith("location:"):
                    parsed = urlparse(line.split(":", 1)[1].strip())
                    if parsed.hostname:
                        host = parsed.hostname
                    break
            if not host and isinstance(addr, tuple) and addr:
                host = str(addr[0])
            if host and _is_private_ipv4(host):
                ips.add(host)
                if len(ips) >= 16:
                    break
    except OSError as exc:
        logger.debug("SSDP fallback discovery unavailable (%s)", type(exc).__name__)
        return set()
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    return ips


def _ssdp_fallback_devices(timeout: float = 2.0) -> list[dict[str, str]]:
    """Probe SSDP MediaRenderer responders on SoundTouch HTTP /info."""
    candidate_ips = sorted(discover_ssdp_ips(timeout=timeout))
    if not candidate_ips:
        return []
    return _configured_devices(candidate_ips)


def discover_systems(timeout: float = DISCOVERY_SCAN_TIMEOUT_SECONDS) -> list[dict[str, str]]:
    """Scan mDNS, then enrich names/IPs with bounded read-only /info identities.

    Falls back to SSDP discovery when mDNS returns no speakers.
    """
    ips = configured_speaker_ips(os.getenv("WISP_SPEAKER_IPS", ""))
    # Explicit addresses avoid Desktop's multicast boundary. Every refresh still
    # reads /info and runs through the same ambiguity/identity registry below.
    if ips:
        return _configured_devices(ips)
    zeroconf = Zeroconf()
    listener = SoundTouchListener()
    try:
        _browser = ServiceBrowser(zeroconf, "_soundtouch._tcp.local.", cast(Any, listener))
        time.sleep(timeout)
    finally:
        zeroconf.close()
    found = _with_device_ids(listener.devices)
    if not found:
        found = _ssdp_fallback_devices(timeout=min(2.0, max(0.5, float(timeout))))
    return found

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
    logger.info("Discovering SoundTouch devices...")
    devices = discover_systems()
    for d in devices:
        logger.info("Found '%s' at %s", d['name'], d['ip'])

# ---------------------------------------------------------------------------
# Device IP Cache
# ---------------------------------------------------------------------------
_device_cache: dict[str, str] = {}  # Unique name → IP, for legacy callers.
_cached_devices: list[dict[str, str]] = []
_devices_by_name: dict[str, dict[str, str]] = {}
_devices_by_id: dict[str, dict[str, str]] = {}
_ambiguous_names: set[str] = set()
_ambiguous_ids: set[str] = set()
_cache_lock = threading.Lock()
_cache_generation = 0
_CACHE_REFRESH_WAIT_SECONDS = (
    DISCOVERY_REFRESH_TIMEOUT_SECONDS + _IDENTITY_LOOKUP_BUDGET_SECONDS
    + _SERVICE_INFO_TIMEOUT_MS / 1000
)
_scan_lock = threading.Lock()
_cache_refresh_thread: threading.Thread | None = None
_cache_refresh_lock = threading.Lock()
_cache_stop_event = threading.Event()


def refresh_cache() -> None:
    """Atomically replace current endpoints without collapsing duplicate names.

    IDs, rather than display names, index devices across a rename or DHCP change.
    Absent IDs are removed: an old IP must not silently become another speaker.
    """
    global _cache_generation

    with _cache_lock:
        generation = _cache_generation
    if not _scan_lock.acquire(timeout=_CACHE_REFRESH_WAIT_SECONDS):
        raise TimeoutError("Another discovery scan is still in progress")
    try:
        with _cache_lock:
            if generation != _cache_generation:
                # Concurrent misses share the completed scan, rather than each
                # queuing another full network scan for the same snapshot.
                return
        devices = discover_systems(timeout=DISCOVERY_REFRESH_TIMEOUT_SECONDS)
        # Repeated mDNS announcements of one endpoint do not make it ambiguous.
        records = {
            (d["name"], d["ip"], d.get("device_id") or ""): {
                "name": d["name"], "ip": d["ip"], "device_id": d.get("device_id") or ""
            }
            for d in devices
        }
        by_name: dict[str, list[dict[str, str]]] = {}
        by_id: dict[str, list[dict[str, str]]] = {}
        for device in records.values():
            by_name.setdefault(device["name"], []).append(device)
            if device["device_id"]:
                by_id.setdefault(device["device_id"], []).append(device)
        ambiguous_names = {name for name, entries in by_name.items() if len(entries) != 1}
        # Multiple names for the same ID/IP are harmless aliases during rename.
        # The same ID at multiple IPs is not safe to choose between automatically.
        ambiguous_ids = {
            device_id for device_id, entries in by_id.items()
            if len({entry["ip"] for entry in entries}) != 1
        }
        unique_names = {
            name: entries[0] for name, entries in by_name.items() if name not in ambiguous_names
        }
        unique_ids = {
            device_id: entries[0] for device_id, entries in by_id.items()
            if device_id not in ambiguous_ids
        }
        with _cache_lock:
            _cached_devices[:] = records.values()
            _device_cache.clear()
            _device_cache.update({name: d["ip"] for name, d in unique_names.items()})
            _devices_by_name.clear()
            _devices_by_name.update(unique_names)
            _devices_by_id.clear()
            _devices_by_id.update(unique_ids)
            _ambiguous_names.clear()
            _ambiguous_names.update(ambiguous_names)
            _ambiguous_ids.clear()
            _ambiguous_ids.update(ambiguous_ids)
            _cache_generation += 1
    finally:
        _scan_lock.release()
    logger.info("Discovery cache refreshed with speakers: %s", list(by_name))
    if ambiguous_names or ambiguous_ids:
        logger.warning("Ambiguous discovery targets: names=%s, IDs=%s",
                       sorted(ambiguous_names), sorted(ambiguous_ids))


def safe_refresh_cache() -> bool:
    """Best-effort cache refresh that never raises to callers/threads."""
    try:
        refresh_cache()
        return True
    except Exception as exc:
        logger.warning("Discovery cache refresh failed: %s", exc)
        return False


def _cached_resolution(name: str, device_id: str | None) -> tuple[dict[str, str] | None, bool]:
    with _cache_lock:
        if device_id is not None:
            device = _devices_by_id.get(device_id)
            ambiguous = device_id in _ambiguous_ids
        else:
            device = _devices_by_name.get(name)
            ambiguous = name in _ambiguous_names
            if device is not None and device["device_id"] in _ambiguous_ids:
                device, ambiguous = None, True
        return (dict(device) if device is not None else None), ambiguous


def invalidate_device(name: str, device_id: str | None = None) -> None:
    """Drop stale cached entries for a speaker so the next lookup refreshes."""
    with _cache_lock:
        if name:
            _device_cache.pop(name, None)
            _devices_by_name.pop(name, None)
            _ambiguous_names.discard(name)
        if device_id:
            _devices_by_id.pop(device_id, None)
            _ambiguous_ids.discard(device_id)
        _cached_devices[:] = [
            entry for entry in _cached_devices
            if entry.get("name") != name and (not device_id or entry.get("device_id") != device_id)
        ]


def resolve_device(name: str, device_id: str | None = None) -> dict[str, str] | None:
    """Resolve a current endpoint, failing closed on ambiguous or missing IDs.

    A supplied ID is authoritative even when the name changes. It never falls
    back to a same-name replacement. Name-only resolution is for legacy callers
    and initial binding; consumers must persist a successful ID themselves and
    verify /info immediately before writes to guard against stale DHCP leases.
    """
    if device_id is not None and not device_id.strip():
        return None
    device, ambiguous = _cached_resolution(name, device_id)
    if device is not None or ambiguous:
        return device
    logger.info("Discovery cache miss for '%s' (ID %s); running fallback scan.", name, device_id)
    if not safe_refresh_cache():
        return None
    return _cached_resolution(name, device_id)[0]


def get_device_ip(name: str) -> str | None:
    """Resolve a unique legacy name; never pick a winner among duplicate names."""
    device = resolve_device(name)
    return device["ip"] if device is not None else None


def get_all_cached_devices() -> list[dict[str, str]]:
    """Return all name/IP/device_id records, including duplicate display names."""
    with _cache_lock:
        return [dict(device) for device in _cached_devices]

def _cache_refresh_loop(stop_event: threading.Event, on_refresh: Callable[[list[dict[str, str]]], None] | None = None, delay_first: bool = False) -> None:
    """Background loop: refresh cache every 5 minutes."""
    if delay_first and stop_event.wait(DISCOVERY_REFRESH_INTERVAL_SECONDS):
        return
    while not stop_event.is_set():
        refreshed = safe_refresh_cache()
        if refreshed and on_refresh is not None:
            on_refresh(get_all_cached_devices())
        if stop_event.wait(DISCOVERY_REFRESH_INTERVAL_SECONDS):
            break

def start_device_cache(on_refresh: Callable[[list[dict[str, str]]], None] | None = None) -> None:
    """Start the background cache refresh thread. Call once at startup."""
    global _cache_refresh_thread

    with _cache_refresh_lock:
        if _cache_refresh_thread is not None and _cache_refresh_thread.is_alive():
            return

        _cache_stop_event.clear()
        initial_refresh_ok = safe_refresh_cache()
        if initial_refresh_ok and on_refresh is not None:
            on_refresh(get_all_cached_devices())

        _cache_refresh_thread = threading.Thread(
            target=_cache_refresh_loop,
            kwargs={
                "stop_event": _cache_stop_event,
                "on_refresh": on_refresh,
                "delay_first": initial_refresh_ok,
            },
            daemon=True,
        )
        _cache_refresh_thread.start()
        logger.info("Background discovery cache refresh thread started.")


def stop_device_cache(timeout: float = 3.0) -> None:
    """Stop the background cache refresh thread if running."""
    global _cache_refresh_thread

    with _cache_refresh_lock:
        _cache_stop_event.set()
        thread = _cache_refresh_thread
        _cache_refresh_thread = None

    if thread is not None and thread.is_alive():
        thread.join(timeout=timeout)

