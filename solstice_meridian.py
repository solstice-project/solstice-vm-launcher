"""Guided embedded Meridian configuration (Solstice 0.6.1).

No network or credential access. The selected native executable remains the
authority on complete chassis validity. The editor patches only the selected
route and explicit shared settings; it does not reserialize the chassis.
"""
from copy import deepcopy
import ipaddress
import re
import tomllib
from urllib.parse import urlsplit

ROUTES = ("Ethernet / TAP", "DLSw", "Snusnu")
ROLE = ("auto", "primary", "secondary")
LINE_HEADER = re.compile(r"^\s*\[\[meridian\.line\]\]\s*(?:#.*)?$")
ANY_HEADER = re.compile(r"^\s*\[\[?[^\[\]]+\]\]?\s*(?:#.*)?$")


def machines(cfg):
    model = cfg.get("machine", {}).get("model")
    if model == "B10" and cfg.get("mfiop", {}).get("code") == "own":
        return ["mfiop"]
    if model == "S38":
        return [f"{n:02X}" for n in range(0x20, 0x28)]
    return []


def section(machine):
    return "mfiop" if machine == "mfiop" else f'communications_line."{machine}"'


def kind(route):
    if route.get("tap"):
        return ROUTES[0]
    if route.get("dlsw"):
        return ROUTES[1]
    return ROUTES[2]


def mac(value):
    if not re.fullmatch(r"[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}", value):
        raise ValueError("Enter MAC addresses as 02:00:00:00:0b:10")
    return value.lower()


def sna(value):
    if not re.fullmatch(r"[A-Za-z0-9@$#]{1,8}\.[A-Za-z0-9@$#]{1,8}", value):
        raise ValueError("Enter SNA names as NETID.NAME (up to eight characters each)")
    return value.upper()


def make_route(machine, station, role, destination, *, tap="", own="", other="",
               target="", cp="", lu="", existing=None):
    if not re.fullmatch(r"[0-9a-fA-F]{1,2}", station):
        raise ValueError("Station must be a hexadecimal byte (for example C1)")
    if role not in ROLE or destination not in ROUTES:
        raise ValueError("Select a role and destination")
    result = {k: v for k, v in (existing or {}).items()
              if k not in {"machine", "station", "role", "tap", "dlsw", "own", "other", "snusnu", "cp", "lu"}}
    result.update(machine=machine, station=station.upper().zfill(2), role=role)
    if destination == ROUTES[2]:
        result.update(snusnu=sna(target), cp=sna(cp))
        if lu:
            result["lu"] = sna(lu)
        if own:
            result["own"] = mac(own)
        if other:
            result["other"] = mac(other)
    else:
        if destination == ROUTES[0]:
            if not tap or any(c.isspace() for c in tap):
                raise ValueError("Enter the existing host TAP interface name")
            result["tap"] = tap
        else:
            result["dlsw"] = True
        result.update(own=mac(own), other=mac(other))
    # Opening an existing route and accepting its equivalent values is a no-op.
    if existing:
        if "role" not in existing and role == "auto":
            result.pop("role", None)
        if existing.get("dlsw") is False and destination != ROUTES[1]:
            result["dlsw"] = False
        if int(existing["station"], 16) == int(result["station"], 16):
            result["station"] = existing["station"]
        for key in ("own", "other", "snusnu", "cp", "lu"):
            if key in result and key in existing and result[key].casefold() == existing[key].casefold():
                result[key] = existing[key]
    return result


def address(value, default=2065):
    """Return host and port without performing DNS; supports bracketed IPv6."""
    if not value or any(c.isspace() for c in value):
        raise ValueError("Enter a network address")
    try:
        ipaddress.ip_address(value)
        if default is not None:
            return value, default
        raise ValueError("Explicit port required")
    except ValueError:
        pass
    match = re.fullmatch(r"\[([^\]]+)\](?::([0-9]+))?", value)
    if match:
        host, port = match.groups()
        ipaddress.IPv6Address(host)
    else:
        match = re.fullmatch(r"([A-Za-z0-9_.-]+)(?::([0-9]+))?", value)
        if not match:
            raise ValueError("Use HOST:PORT or [IPv6]:PORT")
        host, port = match.groups()
    port = int(port) if port is not None else default
    if port is None or not 1 <= port <= 65535:
        raise ValueError("Port must be 1–65535")
    return host, port


def dlsw_config(listen, peers, window):
    if not listen and not peers:
        raise ValueError("DLSw requires a listener or at least one peer")
    result = {}
    if listen:
        host, port = address(listen)
        ipaddress.ip_address(host)  # explicit bind, not an ambiguous DNS result
        if port < 1024:
            raise ValueError("Choose a DLSw listener port of 1024 or higher")
        result["listen"] = listen
    if peers:
        for peer in peers:
            address(peer)
        result["peers"] = peers
    if window:
        if not window.isascii() or not window.isdecimal() or not 1 <= int(window) <= 65535:
            raise ValueError("DLSw window must be 1–65535, or blank")
        result["window"] = int(window)
    return result


def snusnu_config(url, host, token_file):
    parsed = urlsplit(url)
    if (parsed.scheme not in ("ws", "wss") or not parsed.hostname or parsed.username
            or parsed.password or parsed.fragment or parsed.query):
        raise ValueError("Use a ws:// or wss:// concentrator URL without credentials, query or fragment")
    if parsed.scheme == "ws":
        try:
            local = ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            local = parsed.hostname == "localhost"
        if not local:
            raise ValueError("Use wss:// for remote concentrators (plain ws:// only for a local TLS tunnel)")
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise ValueError("Invalid concentrator port")
    if not token_file:
        raise ValueError("Enter the token file path; do not enter the token itself")
    result = {"url": url, "token_file": token_file}
    if host:
        result["host"] = host
    return result


def listener_ports(cfg):
    meridian = cfg.get("meridian", {})
    ports = []
    for table, key, default in (("dlsw", "listen", 2065), ("summary", "http", None)):
        value = meridian.get(table, {}).get(key)
        if value:
            ports.append(address(value, default)[1])
    return ports


def replace_route(text, index, route):
    """One array entry only. Refuse ambiguous/unsupported syntax; prove the result."""
    from solstice_editor import literal
    expected = deepcopy(tomllib.loads(text))
    meridian = expected.setdefault("meridian", {})
    lines = meridian.setdefault("line", [])
    source = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(source) if LINE_HEADER.fullmatch(line.rstrip("\r\n"))]
    if len(starts) != len(lines):
        raise ValueError("Unsupported Meridian array layout; use Raw TOML")
    rendered = ["[[meridian.line]]\n"] + [f"{k} = {literal(v)}\n" for k, v in (route or {}).items()]
    if index is None:
        if route is None:
            raise ValueError("No route selected")
        lines.append(route)
        candidate = text.rstrip("\r\n") + "\n\n" + "".join(rendered)
    else:
        if not 0 <= index < len(lines):
            raise ValueError("No route selected")
        if route == lines[index]:
            return text
        start = starts[index]
        end = next((i for i in range(start + 1, len(source))
                    if ANY_HEADER.fullmatch(source[i].rstrip("\r\n"))), len(source))
        # Retain standalone comments and blanks; only the selected route is rewritten.
        comments = [s for s in source[start+1:end] if not s.strip() or s.lstrip().startswith("#")]
        source[start:end] = (rendered if route is not None else []) + comments
        if route is None:
            lines.pop(index)
            if not lines:
                del meridian["line"]
                if not meridian:
                    del expected["meridian"]
        else:
            lines[index] = route
        candidate = "".join(source)
    if tomllib.loads(candidate) != expected:
        raise ValueError("Unsupported Meridian array layout; no changes made")
    return candidate


def stage_route(text, index, route, shared=None):
    """Atomically change the selected route and its machine endpoint."""
    from solstice_editor import set_value
    cfg = tomllib.loads(text)
    current = cfg.get("meridian", {}).get("line", [])
    old = current[index] if index is not None else None
    if route is not None:
        machine = route["machine"]
        if machine not in machines(cfg):
            raise ValueError("Select an available native B10 or System/38 line")
        if old and old["machine"] != machine:
            raise ValueError("Remove the old route before moving it to a different machine line")
        if shared:
            group, values = shared
            if cfg.get("meridian", {}).get(group) is not None:
                raise ValueError("Shared configuration already exists; review it in Raw TOML")
            for key, value in values.items():
                text = set_value(text, "meridian." + group, key, value)
        # A native B10 must already be own-code; never change MFIOP/LIC topology here.
        if machine != "mfiop":
            text = set_value(text, section(machine), "protocol", "sdlc")
        text = set_value(text, section(machine), "line", "meridian")
    text = replace_route(text, index, route)
    updated = tomllib.loads(text)
    meridian = updated.get("meridian", {})
    routes = meridian.get("line", [])
    for row in routes:
        peers = [r for r in routes if r["machine"] == row["machine"]]
        if len({int(r["station"], 16) for r in peers}) != len(peers):
            raise ValueError("Duplicate station address on the same machine line")
        if len(peers) > 1 and any(r.get("role") == "primary" for r in peers):
            raise ValueError("Multipoint stations cannot use Meridian's primary role")
        if row.get("dlsw") and "dlsw" not in meridian:
            raise ValueError("A DLSw route requires shared DLSw settings")
        if row.get("snusnu") and "snusnu" not in meridian:
            raise ValueError("A Snusnu route requires shared concentrator settings")
    if route is None:
        if not any(r["machine"] == old["machine"] for r in routes):
            text = set_value(text, section(old["machine"]), "line", "")
        if not routes and meridian and not meridian.get("lan"):
            raise ValueError("Removing the last route would leave shared Meridian settings without a line; review and remove them in Raw TOML")
    return text
