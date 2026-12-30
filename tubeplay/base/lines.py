"""Read lines from another program without ever waiting for one."""

import os


class LineReader:
    """The lines that have arrived on a pipe so far."""

    def __init__(self, fd: int) -> None:
        os.set_blocking(fd, False)
        self.fd = fd
        self.open = True
        self._rest = b""

    def read(self) -> list[bytes]:
        """Return the complete lines that are here now. Half a line is kept."""
        while self.open:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                break
            except OSError:
                data = b""
            if not data:
                self.open = False
            self._rest += data
        *lines, self._rest = self._rest.split(b"\n")
        return lines


def write_line(fd: int, text: str) -> bool:
    """Send a line, or return False when the other side is gone or stuck."""
    try:
        os.write(fd, text.encode() + b"\n")
    except OSError:
        return False
    return True
