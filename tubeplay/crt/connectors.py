"""The video outputs a TV could be wired to."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path("/")
_PCI = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]")
_VULKAN_DRIVERS = {
    "nvidia": "*nvidia*",
    "amdgpu": "*radeon*",
    "i915": "*intel*",
    "xe": "*intel*",
}


@dataclass(frozen=True)
class Connector:
    """A video output of a graphics card, as the kernel names it."""

    pci: str
    name: str
    driver: str

    @property
    def label(self) -> str:
        return f"{self.name.replace('HDMI-A', 'HDMI')} ({self.driver})"


def connectors(root: Path | None = None) -> list[Connector]:
    """Return the PCI video outputs, the likeliest first: HDMI on NVIDIA."""
    drm = root if root is not None else ROOT / "sys/class/drm"
    found = []
    for path in drm.glob("card*-*"):
        card, _, name = path.name.partition("-")
        if not name.startswith(("HDMI-A-", "DP-", "DVI-", "VGA-")):
            continue
        device = (drm / card / "device").resolve()
        driver_link = device / "driver"
        if not _PCI.fullmatch(device.name) or not driver_link.is_symlink():
            continue
        found.append(Connector(device.name, name, driver_link.resolve().name))
    return sorted(
        found, key=lambda c: (c.driver != "nvidia", not c.name.startswith("HDMI"), c.name)
    )


def configured_driver(root: Path | None = None) -> str | None:
    """Return the kernel driver of the configured TV output's GPU, if known."""
    base = root if root is not None else ROOT
    try:
        data = json.loads((base / "etc/tubeplay/output.json").read_text())
        pci = str(data["pci"])
    except OSError, ValueError, KeyError, TypeError:
        return None
    if not _PCI.fullmatch(pci):
        return None
    driver_link = base / "sys/bus/pci/devices" / pci / "driver"
    return driver_link.resolve().name if driver_link.is_symlink() else None


def vulkan_driver_select(root: Path | None = None) -> dict[str, str]:
    """Select the Vulkan ICD matching the TV output's GPU so multi-GPU frames stay local."""
    base = root if root is not None else ROOT
    driver = configured_driver(base)
    if driver is None:
        drivers = {c.driver for c in connectors(base / "sys/class/drm")}
        if len(drivers) > 1 and "nvidia" in drivers:
            driver = "nvidia"
    pattern = _VULKAN_DRIVERS.get(driver or "")
    return {"VK_LOADER_DRIVERS_SELECT": pattern} if pattern else {}
