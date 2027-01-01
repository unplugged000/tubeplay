#!/usr/bin/python3 -I
"""tubeplay's administrator helper. Installed as /usr/local/libexec/tubeplay-helper.

It loads or removes the EDID override of one configured output and switches
that output on or off. It refuses an EDID with any mode outside the 15 kHz
line-rate window. It uses only the standard library, and parses the EDID by
itself instead of trusting the code that built it.

    hold            keep the output for one session, and switch it off when nobody has the
                    other end of standard input open any more. See `hold`
    unload          remove the EDID; the TV guard then keeps the output off
    guard on|off    set the TV guard
    boot            apply the TV guard at boot
    status          print the state as JSON
    configure PCI CONNECTOR [on|off]
                    choose the output; not part of the password-free set
"""

import contextlib
import fcntl
import json
import os
import re
import signal
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

H_FREQ_WINDOW = (15_000.0, 16_500.0)
MAX_EDID = 2048
BLOCK = 128
FIRMWARE_NAME = "edid/tubeplay.bin"
CONNECT_SECONDS = 3.0
BOOT_SECONDS = 10.0
# For a session that is just ending. And for one that died: its game has to end, too.
LOCK_SECONDS = 5.0
UNLOAD_SECONDS = 20.0
# GNOME can crash when the TV goes away before it has noticed that a game gave it back.
# See docs/adr/0005.
HAND_BACK_SECONDS = 2.0


class HelperError(Exception):
    """A refusal or failure, with a message for the player."""


def _check_timing(data: bytes) -> None:
    clock = int.from_bytes(data[0:2], "little") * 10_000
    width = data[2] | (data[4] >> 4) << 8
    h_blank = data[3] | (data[4] & 0xF) << 8
    h_total = width + h_blank
    lines = data[5] | (data[7] >> 4) << 8
    v_blank = data[6] | (data[7] & 0xF) << 8
    v_total = lines + v_blank
    if not (width and h_blank and lines and v_blank):
        raise HelperError("the EDID contains an empty or zero-blanking mode")
    if data[17] & 0x80:
        raise HelperError("the EDID contains an interlaced mode")
    h_freq = clock / h_total
    v_freq = h_freq / v_total
    low, high = H_FREQ_WINDOW
    if not low <= h_freq <= high:
        raise HelperError(
            f"the EDID contains {width}x{lines} at {h_freq / 1000:.2f} kHz, "
            f"outside {low / 1000:g} to {high / 1000:g} kHz"
        )
    if not 40.0 <= v_freq <= 80.0:
        raise HelperError(
            f"the EDID contains {width}x{lines} at {v_freq:.2f} Hz, outside 40 to 80 Hz"
        )


def _check_descriptors(data: bytes, *, allow_text: bool) -> int:
    """Check consecutive 18-byte descriptors. Return how many are timings."""
    count = 0
    for at in range(0, len(data) - 17, 18):
        descriptor = data[at : at + 18]
        if descriptor[0:2] != b"\0\0":
            _check_timing(descriptor)
            count += 1
        elif allow_text:
            # Only the name, the range limits without a formula, and unused.
            tag = descriptor[3]
            plain_range = tag == 0xFD and descriptor[10] == 0x01
            if descriptor[2] or not (tag in (0xFC, 0x10) or plain_range):
                raise HelperError(f"the EDID contains an unexpected descriptor {tag:#x}")
        elif any(descriptor):
            raise HelperError("the EDID contains unexpected data after its modes")
    return count


def _check_cta(block: bytes) -> int:
    timings_at = block[2]
    if block[1] != 3 or not 4 <= timings_at <= 127:
        raise HelperError("the EDID has a malformed extension")
    at = 4
    while at < timings_at:
        tag, length = block[at] >> 5, block[at] & 0x1F
        extended = block[at + 1] if tag == 7 and length else None
        # Audio, HDMI identifier, speakers, and video capability. Every other
        # block could add a mode by number.
        if tag == 3:
            if length != 5 or block[at + 1 : at + 4] != b"\x03\x0c\x00":
                raise HelperError("the EDID has an unexpected vendor block")
        elif tag not in (1, 4) and extended != 0:
            raise HelperError(f"the EDID has an unexpected data block {tag}")
        at += 1 + length
    if at != timings_at:
        raise HelperError("the EDID has a malformed data block")
    return _check_descriptors(block[timings_at:127], allow_text=False)


def check_edid(edid: bytes) -> int:
    """Raise HelperError unless every mode is 15 kHz. Return the mode count."""
    if not edid or len(edid) % BLOCK or len(edid) > MAX_EDID:
        raise HelperError("the EDID has a wrong size")
    if edid[0:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        raise HelperError("the data is not an EDID")
    blocks = [edid[i : i + BLOCK] for i in range(0, len(edid), BLOCK)]
    if any(sum(block) % 256 for block in blocks):
        raise HelperError("the EDID has a wrong checksum")
    if edid[126] != len(blocks) - 1:
        raise HelperError("the EDID has a wrong block count")
    if any(edid[35:38]) or edid[38:54] != b"\x01\x01" * 8:
        raise HelperError("the EDID offers standard modes, which are not 15 kHz")
    if edid[24] & 0x01:
        raise HelperError("the EDID allows any refresh rate")
    count = _check_descriptors(edid[54:126], allow_text=True)
    for block in blocks[1:]:
        if block[0] != 0x02:
            raise HelperError("the EDID has an unexpected extension")
        count += _check_cta(block)
    if edid[54:56] == b"\0\0" or not count:
        raise HelperError("the EDID has no preferred mode")
    return count


class Output:
    """The configured output, and the kernel files that control it.

    `root` is `/` except in the tests, which pass a folder of stand-in files.
    """

    def __init__(self, root: Path = Path("/")) -> None:
        self.root = root
        self.config = root / "etc/tubeplay/output.json"
        self.firmware = root / "lib/firmware" / FIRMWARE_NAME
        self.firmware_setting = root / "sys/module/drm/parameters/edid_firmware"
        try:
            data = json.loads(self.config.read_text())
            self.pci: str = str(data["pci"])
            self.connector: str = str(data["connector"])
            self.guard = bool(data["guard"])
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise HelperError("no TV output is configured") from error
        check_names(self.pci, self.connector)

    @property
    def sysfs(self) -> Path:
        """The connector's folder. Card numbers can change between boots."""
        cards = (self.root / "sys/bus/pci/devices" / self.pci / "drm").glob("card*")
        for card in sorted(cards):
            folder = card / f"{card.name}-{self.connector}"
            if folder.is_dir():
                return folder
        raise HelperError(f"{self.connector} was not found on the graphics card")

    def save(self) -> None:
        _write_config(self.config, self.pci, self.connector, guard=self.guard)

    def switch(self, state: str) -> None:
        (self.sysfs / "status").write_text(state)

    def state(self) -> str:
        return (self.sysfs / "status").read_text().strip()

    def _edid_entries(self) -> list[str]:
        if not self.firmware_setting.exists():
            return []
        raw = self.firmware_setting.read_text().strip("\0\n ")
        return [part.strip() for part in raw.split(",") if part.strip()]

    @staticmethod
    def _is_ours(entry: str) -> bool:
        return entry == FIRMWARE_NAME or entry.endswith(f":{FIRMWARE_NAME}")

    def remove_edid(self) -> None:
        # Leave settings that belong to other outputs alone.
        entries = self._edid_entries()
        if any(self._is_ours(entry) for entry in entries):
            kept = [entry for entry in entries if not self._is_ours(entry)]
            # A NUL empties the setting. The kernel would read a line break as
            # a file name and log an error for every output.
            self.firmware_setting.write_text(",".join(kept) if kept else "\0")
        self.firmware.unlink(missing_ok=True)

    def write_edid(self, edid: bytes) -> None:
        """Offer the EDID to the kernel as a firmware file.

        The other route, debugfs, is blocked while Secure Boot is on.
        """
        if not self.firmware_setting.exists():
            raise HelperError("this kernel offers no way to override an EDID")
        entries = self._edid_entries()
        if any(not self._is_ours(entry) for entry in entries):
            raise HelperError("another EDID override is already configured")
        self.firmware.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.firmware.with_suffix(".new")
        temporary.write_bytes(edid)
        temporary.replace(self.firmware)
        self.firmware_setting.write_text(f"{self.connector}:{FIRMWARE_NAME}")


def check_names(pci: str, connector: str) -> None:
    """Refuse names that could point outside the graphics card's folders."""
    if not re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", pci):
        raise HelperError("the graphics card address is malformed")
    if not re.fullmatch(r"(HDMI-A|DP|DVI-[ADI]|VGA)-[0-9]{1,2}", connector):
        raise HelperError("the output name is malformed")


def load(output: Output, edid: bytes) -> dict[str, object]:
    """Load a checked EDID while the output is off, then switch it on."""
    count = check_edid(edid)
    output.switch("off")
    try:
        output.write_edid(edid)
        output.switch("detect")
        deadline = time.monotonic() + CONNECT_SECONDS
        while output.state() != "connected":
            if time.monotonic() >= deadline:
                raise HelperError("nothing is connected to the TV output")
            time.sleep(0.1)
        return {"modes": count}
    except HelperError, OSError:
        unload(output)
        raise


def unload(output: Output) -> None:
    """Switch the output off before the EDID goes away."""
    output.switch("off")
    output.remove_edid()
    if not output.guard:
        output.switch("detect")


def hold(output: Output, orders: BinaryIO) -> None:
    """Keep the output for one session. Each line of `orders` gets an answer.

    An EDID in hexadecimal switches the output on, in place of the one before. `off` ends
    this. So does the end of `orders`, which comes when the last program that had the other
    end open is gone: the session, and native/display/tvborrow.c while a game has the TV.
    The kernel closes it for them, however they end. No signal ends this before.
    """
    for name in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(name, signal.SIG_IGN)
    unload(output)  # Another helper may have been killed.
    print("{}", flush=True)
    try:
        while (line := orders.readline(2 * MAX_EDID + 2)) != b"off\n":
            if not line:
                time.sleep(HAND_BACK_SECONDS)
                return
            try:
                edid = bytes.fromhex(line.decode("ascii"))
            except ValueError as error:
                raise HelperError("the data is not an EDID") from error
            print(json.dumps(load(output, edid)), flush=True)
    finally:
        unload(output)


def boot(output: Output) -> None:
    """Apply the TV guard as soon as the graphics driver has loaded."""
    deadline = time.monotonic() + BOOT_SECONDS
    while output.guard:
        try:
            output.switch("off")
        except HelperError, OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)
        else:
            return


def _write_config(config: Path, pci: str, connector: str, *, guard: bool) -> None:
    config.parent.mkdir(parents=True, exist_ok=True)
    temporary = config.with_suffix(".new")
    temporary.write_text(json.dumps({"pci": pci, "connector": connector, "guard": guard}) + "\n")
    temporary.replace(config)


def configure(root: Path, pci: str, connector: str, *, guard: bool) -> None:
    check_names(pci, connector)
    config = root / "etc/tubeplay/output.json"
    if config.exists():
        try:
            old = Output(root)
        except HelperError:
            old = None
        # Only release a different output; releasing the same port would briefly
        # turn it on without an EDID override while guard=True.
        if old is not None and (old.pci, old.connector) != (pci, connector):
            old.guard = False
            with contextlib.suppress(HelperError, OSError):
                unload(old)
    _write_config(config, pci, connector, guard=guard)
    unload(Output(root))


@contextlib.contextmanager
def _alone(root: Path, seconds: float) -> Iterator[None]:
    """Let one program at a time change the output. A session has it until it ends.

    A second session would switch the TV off under the first one's game.
    """
    path = root / "run/tubeplay-helper.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + seconds
    with path.open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as error:
                if time.monotonic() >= deadline:
                    raise HelperError("another tubeplay session is using the TV") from error
                time.sleep(0.05)
        yield


def run(
    arguments: list[str], root: Path = Path("/"), orders: BinaryIO = sys.stdin.buffer
) -> dict[str, object]:
    """Carry out one command and return what to print."""
    if arguments == ["status"]:
        output = Output(root)
        names = {"pci": output.pci, "connector": output.connector, "guard": output.guard}
        return {**names, "state": output.state()}
    with _alone(root, UNLOAD_SECONDS if arguments == ["unload"] else LOCK_SECONDS):
        match arguments:
            case ["configure", pci, connector, *rest] if rest in ([], ["on"], ["off"]):
                configure(root, pci, connector, guard=rest != ["off"])
            case ["hold"]:
                hold(Output(root), orders)
            case ["unload"]:
                unload(Output(root))
            case ["guard", ("on" | "off") as value]:
                output = Output(root)
                output.guard = value == "on"
                output.save()
                unload(output)
            case ["boot"]:
                boot(Output(root))
            case _:
                raise HelperError("unknown command")
    return {}


def main() -> int:
    os.umask(0o022)
    try:
        print(json.dumps(run(sys.argv[1:])))
    except (HelperError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
