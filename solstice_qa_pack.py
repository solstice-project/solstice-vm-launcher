"""Source locations and display metadata for native Solstice QA packs.

The upstream lexer defines the two escapes and comment boundaries. This module
indexes selected statements and replaces quoted media spans; solstice-qa owns
grammar validation, interpretation and execution.
"""
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import quote, unquote, urlsplit


MAX_PACK = 2 * 1024 * 1024
TAPE_SUFFIXES = (".tap", ".tap.bz2", ".tap.gz", ".tap.xz", ".aws")
OPTICAL_SUFFIXES = tuple(ext + compression for ext in (".iso", ".udf")
                         for compression in ("", ".gz", ".bz2"))
TOKEN = re.compile(r'"(?:[^"\\]|\\["\\])*"|;|[^\s#;"]+')


@dataclass(frozen=True)
class Token:
    value: str
    kind: str
    start: int
    end: int


def tokenize(line):
    """Return the positioned tokens before the first unquoted comment."""
    tokens = []
    i = 0
    while i < len(line):
        if line[i].isspace():
            i += 1
            continue
        if line[i] == "#":
            break
        match = TOKEN.match(line, i)
        if match is None:
            raise ValueError("Unterminated text or unsupported escape")
        raw = match[0]
        if raw.startswith('"'):
            value = re.sub(r'\\(["\\])', r'\1', raw[1:-1])
            kind = "text"
        else:
            value, kind = raw, "semi" if raw == ";" else "word"
        tokens.append(Token(value, kind, i, match.end()))
        i = match.end()
    return tokens, i


def source_lines(source):
    # Rust str::lines splits on newline, not on Unicode line-separator characters.
    lines = source.split("\n")
    return [line + "\n" for line in lines[:-1]] + lines[-1:]


def read_pack(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_PACK + 1)
    if len(data) > MAX_PACK:
        raise ValueError("Pack exceeds the 2 MiB editor limit")
    return data.decode("utf-8")


@dataclass(frozen=True)
class Medium:
    name: str
    location: str
    line: int
    span: tuple[int, int] | None = None
    dependency: str = ""


@dataclass
class Phase:
    number: int
    title: str
    line: int
    boot: str = ""
    budget: str = ""
    stall: str = ""
    from_state: str = ""
    keep: str = ""
    end: str = ""
    steps: list = field(default_factory=list)
    media: set = field(default_factory=set)


@dataclass
class Metadata:
    release: str = ""
    description: str = ""
    machine: list = field(default_factory=list)
    chassis: list = field(default_factory=list)
    displays: list = field(default_factory=list)
    settings: list = field(default_factory=list)
    media: list[Medium] = field(default_factory=list)
    phases: list[Phase] = field(default_factory=list)
    global_media: set = field(default_factory=set)
    diskette_media: set = field(default_factory=set)
    unreadable_media: list[int] = field(default_factory=list)

    def required_media(self, phases):
        names = self.global_media | {
            arg[1:] for arg in self.machine if arg.startswith("$")
        }
        for phase in phases:
            names |= phase.media
        for medium in self.media:
            if medium.name in names and medium.dependency:
                names.add(medium.dependency)
        return names


def inspect(source):
    info = Metadata()
    phase = None
    comments = []
    in_header = True
    for number, line in enumerate(source_lines(source), 1):
        if in_header and line.lstrip().startswith("#"):
            comments.append(line.lstrip()[1:].strip())
        try:
            tokens, comment_at = tokenize(line)
        except ValueError:
            if re.match(r"^\s*media\s+[^\s;]+\s*=", line):
                info.unreadable_media.append(number)
            continue
        if not tokens:
            continue
        in_header = False
        head, *args = (token.value for token in tokens)
        if tokens[0].kind != "word":
            continue
        body = line[tokens[0].end:comment_at].strip()
        if head == "phase" and len(args) == 2 and re.fullmatch(r"\+?[0-9]{1,10}", args[0]):
            phase = Phase(int(args[0]), args[1], number)
            info.phases.append(phase)
        elif phase is None:
            if head == "release" and len(args) == 1:
                info.release = args[0]
            elif head == "machine":
                info.machine.extend(args)
            elif head == "chassis" and len(args) == 4 and args[2] == "=":
                info.chassis.append((args[0], args[1], args[3], number))
            elif head == "display" and len(args) == 2:
                info.displays.append(tuple(args))
            elif head in ("drives", "clock", "grace"):
                info.settings.append(f"{head} {body}")
            elif head == "media":
                if len(args) == 3 and args[1] == "=" and tokens[3].kind == "text":
                    info.media.append(Medium(args[0], args[2], number,
                                             (tokens[3].start, tokens[3].end)))
                elif len(args) == 5 and args[1:3] == ["=", "built"]:
                    dependency = args[4] if args[3] == "from" else ""
                    info.media.append(Medium(args[0], " ".join(args[2:]), number,
                                             dependency=dependency))
                else:
                    info.unreadable_media.append(number)
        elif head == "step":
            phase.steps.append((number, body))
        elif head in ("boot", "budget", "stall", "from", "keep", "end"):
            setattr(phase, "from_state" if head == "from" else head, body)
            if head == "boot" and args:
                ipl = args[0]
                expected = 3 if ipl in ("A", "B", "C", "D") else 2
                if ipl != "continue" and len(args) == expected:
                    phase.media.add(args[-1])
        elif head == "diskette" and len(args) == 2 and args[1] != "out":
            phase.media.add(args[1])
            info.diskette_media.add(args[1])
        if phase is not None or head == "on":
            used = phase.media if phase else info.global_media
            for i, token in enumerate(tokens[:-2]):
                if token.kind != "word" or token.value != "media":
                    continue
                action, name = tokens[i + 1:i + 3]
                if action.kind != "word" or name.kind != "word":
                    continue
                if action.value == "load":
                    used.add(name.value)
                elif action.value == "diskette" and i + 3 < len(tokens):
                    diskette = tokens[i + 3]
                    if diskette.kind == "word" and diskette.value != "out":
                        used.add(diskette.value)
                        info.diskette_media.add(diskette.value)
    info.description = "\n".join(comments).strip()
    return info


def execution_source(source, metadata, replacements):
    lines = source_lines(source)
    for medium in metadata.media:
        if medium.span is None or medium.name not in replacements:
            continue
        value = replacements[medium.name]
        if any(c in value for c in ("\n", "\r", "\x00")):
            raise ValueError(f"{medium.name}: a native pack path must fit on one line")
        quoted = '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
        start, end = medium.span
        index = medium.line - 1
        lines[index] = lines[index][:start] + quoted + lines[index][end:]
    return "".join(lines)


@dataclass(frozen=True)
class Pack:
    path: Path
    upstream: bool
    metadata: Metadata | None
    error: str = ""


def checkout_for(executable):
    if executable:
        for candidate in Path(executable).expanduser().resolve().parents:
            if (candidate / "qa" / "packs").is_dir():
                return candidate
    return None


def discover_packs(executables, custom_dirs=(), imported=()):
    upstream = {root / "qa" / "packs" for exe in executables
                if (root := checkout_for(exe)) is not None}
    found = {}
    # Keep distinct copies with the same name. Collapse overlapping directories,
    # symlinks and hard links, preferring an upstream name for upstream inodes.
    for root, protected in [(p, True) for p in sorted(upstream)] + [
        (Path(p).expanduser(), False) for p in custom_dirs
    ]:
        for directory, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in sorted(files):
                if name.endswith(".pack"):
                    _remember(found, Path(directory) / name, protected)
    for path in imported:
        _remember(found, Path(path).expanduser(), False)
    return sorted(found.values(), key=lambda item: (item.path.name.casefold(), str(item.path)))


def _remember(found, candidate, upstream):
    try:
        if not candidate.is_file():
            return
        path = candidate.resolve()
        stat = path.stat()
    except (OSError, RuntimeError):
        return
    key = (stat.st_dev, stat.st_ino)
    if key not in found:
        try:
            found[key] = Pack(path, upstream, inspect(read_pack(path)))
        except (OSError, ValueError) as exc:
            found[key] = Pack(path, upstream, None, str(exc))


def is_url(value):
    return value.lower().startswith(("http://", "https://"))


def media_kind(value):
    name = unquote(urlsplit(value).path) if is_url(value) else value
    name = name.lower()
    if name.endswith(TAPE_SUFFIXES):
        return "Tape"
    if name.endswith(OPTICAL_SUFFIXES):
        return "Optical"
    return "Other"


def resolve_medium(medium, mappings, root):
    """Resolve the exact path or explicit mapping, without basename guesses."""
    if medium.span is None:
        return "", "Generated by runner"
    explicit = mappings.get(medium.name, "")
    value = explicit or medium.location
    if not is_url(value) and "://" not in value and not Path(value).expanduser().is_absolute():
        if explicit:
            return value, "Use an absolute path or HTTP(S) URL"
        if not root:
            return value, "Set a media root or map this file"
        if is_url(root):
            # Encode the relative filename, preserving escapes and URL query.
            try:
                base = urlsplit(root)
                value = base._replace(path=base.path.rstrip("/") + "/" + quote(value, safe="/%")).geturl()
            except ValueError:
                return root, "Invalid HTTP(S) media root"
        elif "://" in root:
            return root, "Unsupported media root"
        else:
            value = str(Path(root).expanduser().resolve() / value)
    if is_url(value):
        try:
            if any(ord(char) < 32 for char in value):
                raise ValueError
            parsed = urlsplit(value)
            if not parsed.hostname or parsed.scheme not in ("http", "https"):
                raise ValueError
            _ = parsed.port
            filename = unquote(parsed.path.rsplit("/", 1)[-1])
            if "/" in filename or any(ord(char) < 32 for char in filename):
                return value, "Unsupported URL filename"
            value = value.replace(" ", "%20")
        except ValueError:
            return value, "Invalid HTTP(S) URL"
        return value, "Remote · runner checks download"
    if "://" in value:
        return value, "Unsupported URL scheme"
    try:
        # Keep the chosen filename's suffix, even if it is a symlink to a differently named file.
        path = Path(os.path.abspath(Path(value).expanduser()))
        if path.is_file() and os.access(path, os.R_OK):
            return str(path), "Available"
    except (OSError, ValueError):
        pass
    return value, "Missing or unreadable file"


def copy_pack(source, target, overwrite=False):
    target.parent.mkdir(parents=True, exist_ok=True)
    if overwrite:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                         delete=False) as temporary:
            staged = Path(temporary.name)
            try:
                temporary.write(source)
                temporary.flush()
                os.replace(staged, target)
            finally:
                staged.unlink(missing_ok=True)
    else:
        with target.open("x", encoding="utf-8") as stream:
            stream.write(source)
