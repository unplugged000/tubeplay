"""A virtual machine with GNOME on a graphics card of its own, for risky tests.

A game that borrows the TV can crash GNOME, and with it every open program. In
here that harms nobody. The machine runs Ubuntu 26.04, has a card with two
outputs, and shows nothing on the real screen.

    python3 tools/vm/vm.py create             # once: download and install, some minutes
    python3 tools/vm/vm.py run -- COMMAND...  # copy the project in, build it, run a command
    python3 tools/vm/vm.py delete             # remove everything

To check install.sh, run `./install.sh` in it. It has to find all its packages, and then stop
at "No video output found for the TV.", because the outputs of the machine are virtual ones.
It builds nothing: the native parts are there already.

Each run starts from the same disk and forgets its changes. The project is in
~/tubeplay in the machine. What a command writes to ~/results is copied to
build/vm here. Everything else is in ~/.cache/tubeplay-vm.
"""

import argparse
import contextlib
import fcntl
import os
import shlex
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent.parent
CACHE = Path.home() / ".cache/tubeplay-vm"
DOWNLOADS = CACHE / "download"
READY = CACHE / "ready.qcow2"
KEY = CACHE / "key"
TV_PLUG = CACHE / "tv.sock"  # The machine reaches it as port 5900.
SITE = "https://cloud-images.ubuntu.com/releases/resolute/release"
IMAGE = "ubuntu-26.04-server-cloudimg-amd64.img"
KEYRING = "/usr/share/keyrings/ubuntu-cloudimage-keyring.gpg"
MEMORY = "3G"
CPUS = "4"
DISK = "16G"
BOOT_SECONDS = 180
PACKAGES = (
    *("gnome-shell", "gnome-session-bin", "libpam-systemd", "dbus-user-session", "python3-gi"),
    *("gcc", "make", "pkg-config", "libwayland-dev", "libwayland-bin", "wayland-protocols"),
    *("libdrm-dev", "libvulkan-dev", "linux-image-generic"),
    # For native/stage/tvstage.c, which `make all` builds.
    *("libx11-dev", "libxext-dev", "libxtst-dev", "libxrandr-dev"),
    # Only install.sh asks for these.
    *("retroarch", "xvfb", "libsdl3-0"),
)
USER_DATA = """#cloud-config
users:
  - name: player
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    groups: [video, render, input, adm]
    ssh_authorized_keys: ["{key}"]
"""


class MachineError(Exception):
    """The machine cannot do what was asked."""


def say(text: str) -> None:
    print(f"[vm] {text}", flush=True)


def download() -> Path:
    """Fetch Ubuntu's image, and check it against Ubuntu's signed list."""
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    fetch = ("curl", "--fail", "--silent", "--show-error", "--location")
    for name in ("SHA256SUMS", "SHA256SUMS.gpg"):
        subprocess.run([*fetch, "-o", name, f"{SITE}/{name}"], cwd=DOWNLOADS, check=True)
    signed = ["gpgv", "--quiet", "--keyring", KEYRING, "SHA256SUMS.gpg", "SHA256SUMS"]
    subprocess.run(signed, cwd=DOWNLOADS, check=True)
    check = ["sha256sum", "--check", "--ignore-missing", "--strict", "SHA256SUMS"]
    image = DOWNLOADS / IMAGE
    if not image.exists() or subprocess.run(check, cwd=DOWNLOADS, check=False).returncode:
        say(f"downloading {IMAGE}")
        subprocess.run([*fetch, "-o", IMAGE, f"{SITE}/{IMAGE}"], cwd=DOWNLOADS, check=True)
        subprocess.run(check, cwd=DOWNLOADS, check=True)
    return image


def overlay(base: Path, path: Path, *size: str) -> Path:
    """Make a disk that starts as a copy of another and keeps only the changes."""
    path.unlink(missing_ok=True)
    command = ["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", str(base), str(path)]
    subprocess.run([*command, *size], check=True)
    return path


class Machine:
    """A running machine."""

    def __init__(self, disk: Path, *, seed: Path | None = None) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        # Only the installation needs the internet.
        network = f"user,id=net,restrict={'off' if seed else 'on'},hostfwd=tcp:127.0.0.1:{port}-:22"
        # A viewer of the second output can connect and disconnect it. Nothing else listens.
        screen = f"vnc=unix:{TV_PLUG},display=card,head=1"
        command = [
            # The machine must not outlive this program.
            *("setpriv", "--pdeathsig", "KILL"),
            *("qemu-system-x86_64", "-accel", "kvm", "-cpu", "host", "-smp", CPUS, "-m", MEMORY),
            *("-nodefaults", "-display", screen, "-serial", f"file:{CACHE / 'console.log'}"),
            *("-device", "virtio-gpu-pci,id=card,max_outputs=2", "-device", "virtio-rng-pci"),
            *("-drive", f"file={disk},if=virtio,cache=unsafe,discard=unmap"),
            *("-netdev", network, "-device", "virtio-net-pci,netdev=net"),
        ]
        if seed:
            command += ["-drive", f"file={seed},if=virtio,format=raw,readonly=on"]
        self.ssh = [
            *("ssh", "-q", "-i", str(KEY), "-p", str(port), "-o", "StrictHostKeyChecking=no"),
            *("-o", "UserKnownHostsFile=/dev/null", "-o", "IdentitiesOnly=yes", "-F", "none"),
            *(
                "-R",
                f"5900:{TV_PLUG}",
                "-o",
                "ConnectTimeout=5",
                "-o",
                "BatchMode=yes",
                "player@127.0.0.1",
            ),
        ]
        self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL)

    def run(self, command: str, *, check: bool = True, quiet: bool = False) -> int:
        """Run a shell command as the user `player`, who may use sudo."""
        output = subprocess.DEVNULL if quiet else None
        result = subprocess.run(
            [*self.ssh, command],
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            check=False,
        )
        if check and result.returncode:
            raise MachineError(f"this failed in the machine: {command}")
        return result.returncode

    def wait(self) -> None:
        """Wait until the machine answers."""
        deadline = time.monotonic() + BOOT_SECONDS
        while self.run("true", check=False, quiet=True):
            if self.process.poll() is not None:
                raise MachineError("QEMU ended early")
            if time.monotonic() > deadline:
                raise MachineError(f"the machine did not start. See {CACHE / 'console.log'}")
            time.sleep(0.5)

    def put(self, folder: Path, target: str) -> None:
        """Copy the project's files, without what git ignores."""
        names = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=folder,
            check=True,
            capture_output=True,
        ).stdout
        there = b"\0".join(
            n for n in names.split(b"\0") if n and (folder / os.fsdecode(n)).exists()
        )
        pack = subprocess.run(
            ["tar", "--create", "--null", "--files-from=-"],
            cwd=folder,
            input=there,
            check=True,
            capture_output=True,
        ).stdout
        unpack = f"mkdir -p {target} && tar --extract --directory={target}"
        subprocess.run([*self.ssh, unpack], input=pack, check=True)

    def get(self, source: str, target: Path) -> None:
        """Copy a folder's files out of the machine."""
        pack = [*self.ssh, f"mkdir -p {source} && tar --create --directory={source} ."]
        data = subprocess.run(pack, check=True, capture_output=True).stdout
        target.mkdir(parents=True, exist_ok=True)
        unpack = ["tar", "--extract", "--no-same-permissions", f"--directory={target}"]
        subprocess.run(unpack, input=data, check=True)

    def stop(self) -> None:
        self.process.terminate()
        self.process.wait(20)


@contextlib.contextmanager
def only_one() -> Iterator[None]:
    """Let one machine run at a time, because each takes gigabytes of memory."""
    CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
    CACHE.chmod(0o700)
    with (CACHE / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def create() -> None:
    """Build the disk that every run starts from."""
    image = download()
    if not KEY.exists():
        make_key = ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "tubeplay-vm"]
        subprocess.run([*make_key, "-f", str(KEY)], check=True)
    seed_files = CACHE / "seed"
    seed_files.mkdir(exist_ok=True)
    public = KEY.with_suffix(".pub").read_text().strip()
    (seed_files / "user-data").write_text(USER_DATA.format(key=public))
    (seed_files / "meta-data").write_text("instance-id: tubeplay\nlocal-hostname: tubeplay\n")
    seed = CACHE / "seed.iso"
    seed.unlink(missing_ok=True)
    make_seed = ["xorriso", "-as", "mkisofs", "-quiet", "-volid", "cidata", "-joliet", "-rock"]
    subprocess.run([*make_seed, "-output", str(seed), str(seed_files)], check=True)
    READY.unlink(missing_ok=True)
    disk = overlay(image, CACHE / "new.qcow2", DISK)
    machine = Machine(disk, seed=seed)
    try:
        machine.wait()
        say("installing GNOME")
        machine.run("cloud-init status --wait >/dev/null; test -d /run/systemd/system")
        apt = "sudo DEBIAN_FRONTEND=noninteractive apt-get -qq -o Dpkg::Use-Pty=0"
        machine.run(
            f"{apt} update && {apt} install -y --no-install-recommends "
            f"{' '.join(PACKAGES)} >/tmp/apt.log 2>&1 || {{ tail -40 /tmp/apt.log; false; }}"
        )
        machine.put(HERE, "setup")
        machine.run("sh setup/install.sh")
        machine.run("sudo systemctl poweroff", check=False)
        machine.process.wait(90)
    except BaseException:
        machine.stop()
        raise
    disk.replace(READY)
    say(f"ready: {READY}")


def run(command: list[str]) -> int:
    """Run a command in a fresh machine. Return its exit code."""
    if not READY.exists():
        raise MachineError("there is no machine yet. Run: python3 tools/vm/vm.py create")
    disk = overlay(READY, CACHE / "run.qcow2")
    started = time.monotonic()
    machine = Machine(disk)
    try:
        machine.wait()
        machine.put(PROJECT, "tubeplay")
        machine.run("make -s -C tubeplay all build/standin/retroarch")
        say(f"the machine is up after {time.monotonic() - started:.0f} s")
        code = machine.run(f"cd tubeplay && {shlex.join(command)}", check=False)
        machine.get("results", PROJECT / "build/vm")
        return code
    finally:
        machine.stop()
        disk.unlink(missing_ok=True)


def delete() -> None:
    """Remove the machine, its key and the downloaded image."""
    if CACHE.exists():
        shutil.rmtree(CACHE)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("action", choices=["create", "run", "delete"])
    parser.add_argument("command", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    command = options.command[1:] if options.command[:1] == ["--"] else options.command
    try:
        with only_one():
            if options.action == "create":
                create()
            elif options.action == "delete":
                delete()
            elif command:
                return run(command)
            else:
                parser.error("say which command to run")
    except (MachineError, subprocess.CalledProcessError) as error:
        say(str(error))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
