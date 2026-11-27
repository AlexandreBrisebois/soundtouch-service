"""Multi-room zone management helpers using Bose SoundTouch local XML API."""
from typing import Any
import xml.etree.ElementTree as ET

from app.core import control, status
from app.core.constants import HTTP_GET_TIMEOUT_SECONDS, HTTP_POST_TIMEOUT_SECONDS


def get_zone(ip: str, *, timeout: float = HTTP_GET_TIMEOUT_SECONDS) -> dict[str, Any] | None:
    """Fetch current multi-room zone membership for the speaker at ``ip``."""
    root = status._get_xml(ip, "getZone", "zone", timeout=timeout)
    if root is None:
        return None
    members: list[dict[str, str | None]] = []
    for member in root.findall("member"):
        device_id = (member.text or "").strip()
        if not device_id:
            continue
        members.append({
            "ip": member.get("ipaddress") or None,
            "device_id": device_id,
            "role": member.get("role") or None,
        })
    return {
        "master": (root.get("master") or "").strip() or None,
        "members": members,
    }


def _zone_xml(master_id: str, members: list[dict[str, str]]) -> str:
    root = ET.Element("zone", {"master": master_id})
    for member in members:
        device_id = str(member.get("device_id") or "").strip()
        ip = str(member.get("ip") or "").strip()
        if not device_id or not ip:
            continue
        child = ET.SubElement(root, "member", {"ipaddress": ip})
        child.text = device_id
    return '<?xml version="1.0" ?>' + ET.tostring(root, encoding="unicode")


def set_zone(
    master_ip: str,
    master_id: str,
    members: list[dict[str, str]],
    *,
    timeout: float = HTTP_POST_TIMEOUT_SECONDS,
) -> bool:
    """Create or replace a zone group mastered by ``master_id``."""
    if not master_id or not master_ip:
        return False
    return control._post_command(master_ip, "setZone", _zone_xml(master_id, members), timeout=timeout)


def add_zone_slave(
    master_ip: str,
    master_id: str,
    slave: dict[str, str],
    *,
    timeout: float = HTTP_POST_TIMEOUT_SECONDS,
) -> bool:
    """Add one slave speaker to an existing zone."""
    if not master_id or not master_ip:
        return False
    return control._post_command(master_ip, "addZoneSlave", _zone_xml(master_id, [slave]), timeout=timeout)


def remove_zone_slave(
    master_ip: str,
    master_id: str,
    slave: dict[str, str],
    *,
    timeout: float = HTTP_POST_TIMEOUT_SECONDS,
) -> bool:
    """Remove one slave speaker from an existing zone."""
    if not master_id or not master_ip:
        return False
    return control._post_command(master_ip, "removeZoneSlave", _zone_xml(master_id, [slave]), timeout=timeout)


def disband_zone(
    master_ip: str,
    master_id: str,
    *,
    timeout: float = HTTP_POST_TIMEOUT_SECONDS,
) -> bool:
    """Disband the zone mastered by ``master_id``."""
    return set_zone(master_ip, master_id, [], timeout=timeout)
