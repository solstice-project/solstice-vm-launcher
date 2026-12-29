"""Experimental local guest automation through Solstice's shared TN5250 display.

Only the full repaint produced on attaching to a supported Solstice display is
decoded. Unknown orders, ambiguous fields and screens not explicitly recognized
are rejected for input. No guest credentials, raw captures or fallback to power
off / process signals. See upstream docs/console.md and link.rs.
"""
import argparse
from dataclasses import dataclass
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import socket
import time

import solstice_launcher as core
import solstice_hardware as hw
import solstice_media_manager as media

COMMAND = "PWRDWNSYS OPTION(*IMMED) RESTART(*NO)"
SHUTDOWN_SUBMITTED = "PWRDWNSYS submitted once. Waiting for guest power-down…"
IAC, EOR, SB, SE = 255, 239, 250, 240
WILL, WONT, DO, DONT = 251, 252, 253, 254
BINARY, TTYPE, EOR_OPT = 0, 24, 25
READS = (b"\x04\x52\x00\x00", b"\x04\x42\x00\x00")


class Refused(ValueError):
    """No guest input submitted."""


@dataclass(frozen=True)
class Field:
    start: int
    length: int
    ffw: int
    attr: int
    fcws: tuple


@dataclass(frozen=True)
class Screen:
    rows: int
    cols: int
    cells: bytes
    fields: tuple
    cursor: tuple
    read: bytes
    digest: str

    def lines(self):
        # Never display hidden fields or retain unredacted screen diagnostics.
        cells = bytearray(self.cells)
        for field in self.fields:
            if field.attr & 7 == 7:
                cells[field.start:field.start + field.length] = b"\x40" * field.length
        return tuple("".join(chr(c).encode("latin1").decode("cp037") if c >= 0x40 else " "
                             for c in cells[i:i + self.cols]).rstrip()
                     for i in range(0, len(cells), self.cols))

    def command_field(self, command=COMMAND):
        lines = self.lines()
        header = lines[0].upper()
        title = re.search(r"\b(?:AS/400|OS/400|IBM I|ISERIES)\s+MAIN MENU\b", header)
        command_entry = re.search(r"\bCOMMAND ENTRY\b", header)
        if not (title or command_entry):
            raise Refused("Not a recognized English Main Menu or Command Entry panel. Return to the main menu.")
        if self.read not in READS:
            raise Refused("No supported pending input read (keyboard may be inhibited).")
        if any(f.attr & 7 == 7 for f in self.fields):
            raise Refused("Hidden input field present; no command will be entered.")
        matches = []
        for f in self.fields:
            row, col = divmod(f.start, self.cols)
            if f.ffw not in (0x4000, 0x5000) or f.fcws or f.length < len(command):
                continue
            if row == 0 or row >= self.rows - 1 or col < 4:
                continue
            prefix = lines[row][:col].strip()
            if prefix != "===>":
                continue
            previous = lines[row - 1].strip().upper()
            if not (re.fullmatch(r"(?:SELECTION|CHOICE) OR COMMAND\s*(?::)?", previous)
                    or command_entry and re.fullmatch(r"COMMAND\s*(?::)?", previous)):
                continue
            if any(b not in (0, 0x40) for b in self.cells[f.start:f.start + f.length]):
                raise Refused("Command field is not empty.")
            if any(other != f and other.start < f.start + f.length
                   and f.start < other.start + other.length for other in self.fields):
                raise Refused("Overlapping screen fields.")
            if self.cursor != (row + 1, col + 1):
                raise Refused("Cursor is not at the beginning of the command field.")
            matches.append(f)
        if len(matches) != 1:
            raise Refused("No unique, empty, supported command field. Return to the English main menu.")
        # No alternate modified fields may be silently submitted or discarded.
        if any(f != matches[0] and f.ffw & 0x0800 for f in self.fields):
            raise Refused("Another field is marked modified.")
        return matches[0]


def decode_repaint(ds):
    """Decode the exact Clear + WTD + SBA/SF/RA/IC grammar of build_image(true).
    This intentionally is not a general 5250 terminal emulator.
    """
    if ds.startswith(b"\x04\x40\x04\x11"):
        rows, cols, i = 24, 80, 6
    elif ds.startswith(b"\x04\x20\x00\x04\x11"):
        rows, cols, i = 27, 132, 7
    else:
        raise Refused("Not a supported full Solstice screen repaint.")
    if len(ds) < i:
        raise Refused("Truncated Write To Display header.")
    n = rows * cols
    cells = bytearray(b"\x40" * n)
    fields, cursor, pending = [], None, b""
    pos = 0
    def take(k):
        nonlocal i
        if i + k > len(ds):
            raise Refused("Truncated screen order.")
        b = ds[i:i+k]
        i += k
        return b
    def address():
        r, c = take(2)
        if not (1 <= r <= rows and 1 <= c <= cols):
            raise Refused("Invalid screen address.")
        return (r - 1) * cols + c - 1
    def paint(b):
        nonlocal pos
        if pos + len(b) > n:
            raise Refused("Screen write exceeds presentation space.")
        cells[pos:pos + len(b)] = b
        pos += len(b)
    while i < len(ds):
        op = take(1)[0]
        if op == 0x11:
            pos = address()
        elif op == 0x13:
            a = address()
            cursor = (a // cols + 1, a % cols + 1)
            if i != len(ds) and ds[i:] not in (*READS, b"\x04\x72"):
                raise Refused("Unsupported orders after cursor.")
        elif op == 0x02:
            last = address()
            value = take(1)
            if last < pos:
                raise Refused("Wrapping repeat not supported.")
            paint(value * (last - pos + 1))
        elif op == 0x1d:
            ffw = int.from_bytes(take(2), "big")
            fcws = []
            while i < len(ds) and ds[i] & 0xc0 == 0x80:
                fcws.append(int.from_bytes(take(2), "big"))
            attr = take(1)[0]
            length = int.from_bytes(take(2), "big")
            if not 0x20 <= attr <= 0x3f or not length or pos + 1 + length > n:
                raise Refused("Invalid field definition.")
            paint(bytes([attr]))
            fields.append(Field(pos, length, ffw, attr, tuple(fcws)))
            start = i
            while i < len(ds) and i - start < length and (ds[i] == 0 or ds[i] >= 0x40):
                i += 1
            paint(ds[start:i])
        elif op == 0x04:
            pending = ds[i-1:]
            if pending not in (*READS, b"\x04\x72"):
                raise Refused("Unsupported read or additional command.")
            break
        elif op >= 0x20:
            paint(bytes([op]))
        else:
            raise Refused(f"Unsupported repaint order 0x{op:02x}.")
    if cursor is None:
        raise Refused("Repaint has no cursor.")
    return Screen(rows, cols, bytes(cells), tuple(fields), cursor, pending,
                  hashlib.sha256(ds).hexdigest())


def wrap_record(data):
    raw = (len(data) + 10).to_bytes(2, "big") + bytes.fromhex("12a0000004000003") + data
    return raw.replace(b"\xff", b"\xff\xff") + b"\xff\xef"


def unpack_record(raw):
    if len(raw) < 10 or int.from_bytes(raw[:2], "big") != len(raw) or raw[2:4] != b"\x12\xa0":
        raise Refused("Invalid TN5250 record.")
    offset = 6 + raw[6]
    if offset < 10 or offset > len(raw) or raw[4:6] != b"\x00\x00":
        raise Refused("Unsupported TN5250 record header.")
    return raw[offset:]


class Telnet:
    """Small bounded RFC1205 transport; only negotiate and receive until send."""
    def __init__(self, sock, terminal):
        self.sock, self.terminal = sock, terminal.encode("ascii")
        self.state = "data"
        self.verb = None
        self.buffer = bytearray()
        self.sub = bytearray()
        self.records = []

    def feed(self, data):
        for b in data:
            if self.state == "data":
                if b == IAC:
                    self.state = "iac"
                else:
                    self.buffer.append(b)
            elif self.state == "iac":
                if b == IAC:
                    self.buffer.append(b)
                    self.state = "data"
                elif b == EOR:
                    self.records.append(bytes(self.buffer))
                    self.buffer.clear()
                    self.state = "data"
                elif b in (WILL, WONT, DO, DONT):
                    self.verb, self.state = b, "option"
                elif b == SB:
                    self.sub.clear()
                    self.state = "sub"
                else:
                    raise Refused("Unexpected telnet command.")
            elif self.state == "option":
                if self.verb == DO:
                    self.sock.sendall(bytes([IAC, WILL if b in (BINARY, TTYPE, EOR_OPT) else WONT, b]))
                elif self.verb == WILL:
                    self.sock.sendall(bytes([IAC, DO if b in (BINARY, EOR_OPT) else DONT, b]))
                elif b in (BINARY, EOR_OPT, TTYPE):
                    raise Refused("Required telnet negotiation declined.")
                self.state = "data"
            elif self.state == "sub":
                if b == IAC:
                    self.state = "sub_iac"
                else:
                    self.sub.append(b)
            elif self.state == "sub_iac":
                if b != SE or self.sub != bytes([TTYPE, 1]):
                    raise Refused("Unexpected telnet subnegotiation.")
                self.sock.sendall(bytes([IAC, SB, TTYPE, 0]) + self.terminal + bytes([IAC, SE]))
                self.state = "data"
            if len(self.buffer) > 65535 or len(self.sub) > 1024 or len(self.records) > 32:
                raise Refused("Excess console data.")

    def receive(self, timeout=5):
        until = time.monotonic() + timeout
        while not self.records:
            self.sock.settimeout(max(0.001, until - time.monotonic()))
            data = self.sock.recv(8192)
            if not data:
                raise Refused("Console disconnected.")
            self.feed(data)
            if time.monotonic() >= until and not self.records:
                raise Refused("No complete console repaint.")
        return decode_repaint(unpack_record(self.records.pop(0)))

    def quiet(self):
        if self.records or self.buffer or self.state != "data":
            raise Refused("Console changed; inspect again.")
        self.sock.settimeout(0.2)
        try:
            data = self.sock.recv(8192)
        except socket.timeout:
            return
        if data:
            raise Refused("Console changed; inspect again.")
        raise Refused("Console disconnected.")

    def send_shutdown(self, screen):
        field = screen.command_field()
        row, col = divmod(field.start, screen.cols)
        row, col = row + 1, col + 1
        data = bytes([row, col, 0xf1, 0x11, row, col]) + COMMAND.encode("cp037")
        self.sock.settimeout(3)
        self.sock.sendall(wrap_record(data))


@dataclass(frozen=True)
class Target:
    vm: Path
    session: Path
    control_host: str
    control_port: int
    console_port: int
    terminal: str


@dataclass(frozen=True)
class Preview:
    target: Target
    screen: Screen
    clients: int


def endpoint(value):
    host, p = value.strip().rsplit(":", 1)
    host = host.strip("[]")
    ip = ipaddress.ip_address(host)
    if ip.is_unspecified:
        host = "::1" if ip.version == 6 else "127.0.0.1"
    elif not ip.is_loopback:
        raise Refused("Initial shutdown support requires a loopback control listener.")
    port = int(p)
    if not 1 <= port <= 65535:
        raise Refused("Invalid control port.")
    return host, port


def target_for(vm, *, panel=False):
    vm = Path(vm).resolve(strict=True)
    if media.machine_state(vm) != "running":
        raise Refused("VM is not confirmed running.")
    cfg = core.read_chassis(vm)
    if panel:
        if hw.supports_resume(cfg, vm):
            raise Refused("Native panel keys require a B10 2507 running own-code")
        port, device = 0, ""
    else:
        if hw.console_protocol(cfg) != "TN5250":
            raise Refused("Use the plain Telnet console to issue PWRDWNSYS on this VM.")
        device, port = core.console_device(cfg), core.console_port(cfg)
        if not re.fullmatch(r"\d{4}-[A-Za-z0-9]+", device) or type(port) is not int or not 1 <= port <= 65535:
            raise Refused("No supported TN5250 console at station 0.0.")
    if cfg.get("machine", {}).get("model") == "S38":
        raise Refused("System/38 is not OS/400.")
    session = (vm / "sessions/current").resolve(strict=True)
    if session.parent != (vm / "sessions").resolve() or not session.is_dir():
        raise Refused("Unexpected current session path.")
    candidates = (session / "control.port").read_text().splitlines()
    for line in candidates:
        try:
            host, control_port = endpoint(line)
            return Target(vm, session, host, control_port, port, "IBM-" + device)
        except (ValueError, Refused):
            pass
    raise Refused("No supported local control endpoint.")


def status(target):
    return control_request(target, "status")["status"]


def control_request(target, request, *, panel=False, **fields):
    if request == "snapshot" and not hw.supports_resume(core.read_chassis(target.vm), target.vm):
        raise Refused("Launcher snapshots and resume are unavailable with a B10 own-code 2507")
    current = target_for(target.vm, panel=True) if panel else target_for(target.vm)
    if current != target:
        raise Refused("Running machine or session changed.")
    deadline = time.monotonic() + 4
    with socket.create_connection((target.control_host, target.control_port), timeout=3) as sock:
        with sock.makefile("rb") as stream:
            def line():
                sock.settimeout(max(0.001, deadline - time.monotonic()))
                raw = stream.readline(65537)
                if not raw or len(raw) > 65536 or time.monotonic() >= deadline:
                    raise Refused("Incomplete control response.")
                return json.loads(raw)
            hello = line()
            if (hello.get("hello") != "solstice-control" or hello.get("protocol") != 1
                    or Path(hello.get("dir", "")).resolve() != target.vm
                    or hello.get("session") != target.session.name):
                raise Refused("Control endpoint identity does not match the selected VM.")
            sock.sendall(json.dumps({"id": 1, "request": request, **fields}).encode() + b"\n")
            for _ in range(2048):
                reply = line()
                if reply.get("id") == 1 and "ok" in reply:
                    if reply["ok"] is not True:
                        raise Refused("Control request refused. " + str(reply.get("error") or reply.get("said") or ""))
                    if request == "status" and Path(reply["status"].get("dir", "")).resolve() != target.vm:
                        raise Refused("Status belongs to a different VM.")
                    return reply
            raise Refused("No control response.")


def panel_status(target):
    return control_request(target, "status", panel=True)["status"]


def panel_operation(target, operation, value):
    core.require_mutable(target.vm)
    info = panel_status(target)
    if info.get("state") not in ("running", "booting"):
        raise Refused("Native panel operations require a powered-on machine")
    manual = info.get("keylock") in ("M", "manual", "Manual")
    if operation == "key" and value in ("select-up", "select-down", "enter", "delayed-off"):
        if value == "enter" and re.match(r"^\s*(?:03|22)\b", info.get("panel_display") or ""):
            raise Refused("This function can stop the running guest and is unavailable through this panel")
        fields = {"key": value}
    elif operation == "keylock" and value in ("M", "N"):
        fields = {"position": "manual" if value == "M" else "normal"}
    elif operation == "ipl-type" and value in ("A", "B", "C", "D"):
        if not manual:
            raise Refused("Switch the keylock to Manual before selecting an IPL type")
        fields = {"type": value}
    elif operation == "cpfunction" and type(value) is int and 0 <= value <= 255:
        if value in (3, 22) or (not manual and (value == 2 or value >= 20)):
            raise Refused("This function is unavailable in the current keylock position or unsupported")
        fields = {"function": str(value)}
    else:
        raise Refused("Unsupported B10 panel operation")
    return control_request(target, operation, panel=True, **fields)


def running_console(target, *, states=("running",)):
    info = status(target)
    console = info.get("console", {})
    clients = console.get("clients")
    if info.get("state") not in states or console.get("port") != target.console_port or type(clients) is not int:
        raise Refused("Guest is not running with the expected console.")
    addresses = console.get("addresses")
    if not isinstance(addresses, list) or not any(a in ("127.0.0.1", "0.0.0.0", "::", "::1") for a in addresses):
        raise Refused("Console is not reachable on loopback.")
    host = "127.0.0.1" if any(a in ("127.0.0.1", "0.0.0.0") for a in addresses) else "::1"
    return host, clients


def inspect(vm):
    """Read-only. A temporary console client leaves without an input record."""
    target = target_for(vm)
    host, clients = running_console(target)
    with socket.create_connection((host, target.console_port), timeout=3) as sock:
        screen = Telnet(sock, target.terminal).receive()
    return Preview(target, screen, clients)


def capture_preview(vm):
    """Read-only thumbnail, including IPL and standby console panels."""
    target = target_for(vm)
    host, clients = running_console(target, states=("running", "booting", "standby", "paused"))
    with socket.create_connection((host, target.console_port), timeout=3) as sock:
        screen = Telnet(sock, target.terminal).receive()
    # Return only redacted text, never retain the raw screen/hidden field data.
    if target_for(vm) != target:
        raise Refused("VM session changed during capture.")
    return target.session, screen.rows, screen.cols, screen.lines()


def shutdown(preview, progress=lambda msg: None, timeout=340):
    """Send exactly one OS/400 shutdown on the confirmed, unchanged screen.

    Other clients may remain attached. There is no atomic keyboard reservation;
    avoid typing during confirmation/submission.
    """
    target = preview.target
    core.require_mutable(target.vm)
    preview.screen.command_field()
    host, _ = running_console(target)
    log = target.session / "operator.log"
    before = log.stat().st_size if log.is_file() else 0
    progress("Rechecking the console before sending PWRDWNSYS…")
    with socket.create_connection((host, target.console_port), timeout=3) as sock:
        link = Telnet(sock, target.terminal)
        screen = link.receive()
        screen.command_field()
        if screen.digest != preview.screen.digest:
            raise Refused("Console changed since preview; inspect again.")
        # Revalidate the running session and endpoint, not the client count.
        actual_host, _ = running_console(target)
        if actual_host != host:
            raise Refused("Console endpoint changed; no command sent.")
        link.quiet()
        # A send failure is ambiguous (some or all bytes may have reached guest).
        try:
            link.send_shutdown(screen)
        except OSError as exc:
            raise RuntimeError("Shutdown submission uncertain; inspect the guest manually. Do not blindly retry.") from exc
    progress(SHUTDOWN_SUBMITTED)
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if media.machine_state(target.vm) == "stopped":
            if (target.vm / "sessions/current").resolve() != target.session:
                return "VM session changed; shutdown result unverified."
            try:
                with log.open("rb") as f:
                    f.seek(before)
                    tail = f.read(1024 * 1024)
                if b"GUEST POWERED OFF THE MACHINE" in tail.upper():
                    return "Guest powered off and released its VM lock."
            except OSError:
                pass
            return "VM stopped, but guest power-off was not confirmed in the operator log. Review the logs before reuse."
        time.sleep(1)
    return "Shutdown submitted; VM has not released its lock within the wait limit. Check the console and logs. No force stop or retry was attempted."


def reported_guest_poweroff(log, rc):
    """Suppress only a verified power-off from this exact launch's own log."""
    if rc != 4:
        return False
    try:
        log = Path(log)
        with log.open("rb") as stream:
            stream.seek(max(0, log.stat().st_size - 65536))
            return b"GUEST POWERED OFF THE MACHINE" in stream.read(65536).upper()
    except OSError:
        return False


def main():
    parser = argparse.ArgumentParser(description="Read-only experimental Solstice console inspection")
    parser.add_argument("vm", type=Path)
    args = parser.parse_args()
    try:
        preview = inspect(args.vm)
        print("\n".join(preview.screen.lines()))
        try:
            field = preview.screen.command_field()
            print(f"\nRecognized command field: row {field.start // preview.screen.cols + 1}, "
                  f"column {field.start % preview.screen.cols + 1}, length {field.length}")
        except Refused as exc:
            print("\nNot ready for shutdown: " + str(exc))
        print(f"Other console clients at inspection: {preview.clients}. No input sent.")
    except (ValueError, OSError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
