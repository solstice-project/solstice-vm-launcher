"""Offline, read-only system reference code lookup.

The bundled catalog contains original summaries and source-tagged identifiers. Optional local reference
PDFs are indexed in memory, never copied into launcher settings or the repo.
"""
from dataclasses import dataclass
from pathlib import Path
import re
import json
import shutil
import subprocess

WORD = re.compile(r"(?<![A-Za-z0-9])(?:[0-9A-F]{8}|[0-9A-F]{4}[ \t][0-9A-F]{4})(?![A-Za-z0-9])", re.I)
PATTERN = re.compile(r"[0-9A-FX]{8}")
HEADER = re.compile(r"^\s*SRC\s+Meaning\s+Action\s+First\s+Last\s+Seen in\s+Posted by\s+Src\s*$")
ROW = re.compile(r"^\s*([0-9A-Fa-fxX]{8})\s+")


@dataclass(frozen=True)
class Entry:
    code: str
    meaning: str
    action: str
    source: str
    evidence: str = ""
    locator: str = ""
    releases: tuple = ()
    models: tuple = ()
    machine_types: tuple = ()
    platforms: tuple = ()
    classes: str = ""
    kind: str = "reference"
    note: str = ""


def normalize(value):
    code = "".join(value.strip().split()).upper()
    if not re.fullmatch(r"[0-9A-F]{8}", code):
        raise ValueError("Enter an eight-digit hexadecimal SRC (for example A6005001).")
    return code


def matches(pattern, code):
    return all(p == "X" or p == c for p, c in zip(pattern, code))


def load_catalog(path=None):
    """Read the standalone versioned catalog; expand grouped code identifiers."""
    path = Path(path) if path else Path(__file__).with_name("src_catalog.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError("Unsupported SRC catalog schema")
    entries = []
    for row in data["entries"]:
        fields = dict(row)
        codes = fields.pop("codes", None)
        if codes is None:
            codes = [fields.pop("code")]
        for name in ("releases", "models", "machine_types", "platforms"):
            fields[name] = tuple(fields.get(name, ()))
        for code in codes:
            if not PATTERN.fullmatch(code) or not fields.get("source") or not fields.get("meaning"):
                raise ValueError("Invalid SRC catalog entry: " + str(code))
            entries.append(Entry(code=code, **fields))
    return tuple(entries)


BUILTIN = load_catalog()
KNOWN_EXACT = {e.code for e in BUILTIN if "X" not in e.code}
KNOWN_FAMILIES = tuple(e for e in BUILTIN if "X" in e.code and e.kind != "category" and e.code.count("X") <= 2)


@dataclass(frozen=True)
class Context:
    release: str = ""
    model: str = ""
    machine_type: str = ""
    platform: str = ""


def release_key(value):
    match = re.fullmatch(r"V(\d+)R(\d+)(?:M(\d+))?", value.upper())
    return match.groups() if match else None


def release_matches(documented, selected):
    left, right = release_key(documented), release_key(selected)
    if left and right:
        return left[:2] == right[:2] and (left[2] is None or right[2] is None or left[2] == right[2])
    return documented.upper() == selected.upper()


def applicability(entry, context):
    """Return a scope assessment, not a claim of compatibility."""
    context = context or Context()
    matched, different, unknown = [], [], []
    for label, documented, selected, compare in (
        ("release", entry.releases, context.release, release_matches),
        ("model", entry.models, context.model, lambda a, b: a.upper() == b.upper()),
        ("machine type", entry.machine_types, context.machine_type, lambda a, b: a.upper() == b.upper()),
        ("platform", entry.platforms, context.platform, lambda a, b: a.upper() == b.upper()),
    ):
        if not documented:
            continue
        if not selected or selected.lower() == "unknown":
            unknown.append(label)
        elif any(compare(value, selected) for value in documented):
            matched.append(label)
        else:
            different.append(label)
    if different:
        return (3, 0, "Different documented " + ", ".join(different) + "; reference only")
    if matched and not unknown:
        return (0, -len(matched), "Matches selected " + ", ".join(matched))
    if matched:
        return (1, -len(matched), "Partial scope match; unknown " + ", ".join(unknown))
    if unknown:
        return (2, 0, "Documented scope; selected context insufficient")
    return (2, 0, "Applicability not established")


def entry_matches(entry, code):
    return (not entry.classes or code[0] in entry.classes) and matches(entry.code, code)


def ranked(entries, context=None):
    # Specific descriptions precede generic category summaries within the same
    # applicability tier. Retain every alternative, including mismatches.
    def key(entry):
        tier, specificity, _ = applicability(entry, context)
        # A coarse category is supplemental to a detailed non-conflicting
        # interpretation, even when the category has a closer hardware scope.
        tier = max(tier, 2) if entry.kind == "category" else tier
        return (tier, entry.kind == "category", entry.code.count("X"), specificity, entry.source, entry.locator)
    return sorted(entries, key=key)


def log_codes(line):
    """Return spans for explicit SRC lines or standalone/known attention codes.

    Do not treat arbitrary instruction addresses or hex dump words as SRCs.
    Unknown hardware SRCs can still be entered in manual lookup.
    """
    if line.lstrip().startswith("MFIOP|"):
        return []
    if line.lstrip().startswith("PANEL|"):
        panel = re.search(r"\bfn11\s+([0-9a-fA-F]{8})\b", line)
        if panel:
            return [(panel.start(1), panel.end(1), normalize(panel.group(1)))]
        # Other panel display words may be data or a selected function.
        return []
    marker = re.search(r"\bSRC\b", line, re.I)
    explicit = False
    found = []
    for m in WORD.finditer(line):
        code = normalize(m.group())
        standalone = line.strip() == m.group()
        # Explicit SRC context is required for unknown embedded codes and broad families.
        after_marker = marker is not None and m.start() >= marker.end() and not explicit
        known = (not after_marker and (code in KNOWN_EXACT or any(entry_matches(e, code) for e in KNOWN_FAMILIES)))
        if after_marker or standalone or known:
            found.append((m.start(), m.end(), code))
        if after_marker:
            explicit = True
    return found


class Index:
    def __init__(self, entries=()):
        self.exact = {}
        self.families = {}
        self.count = 0
        for entry in entries:
            code = entry.code.upper()
            if not PATTERN.fullmatch(code):
                continue
            target = self.families if "X" in code else self.exact
            target.setdefault(code, []).append(entry)
            self.count += 1

    def lookup(self, code):
        code = normalize(code)
        exact = self.exact.get(code, [])
        patterns = sorted((p for p in self.families if matches(p, code)),
                          key=lambda p: (p.count("X"), p))
        # Distinct exact and family results remain visible, not merged.
        return [e for e in [*exact, *(e for p in patterns for e in self.families[p])] if entry_matches(e, code)]


GUIDE = Index(BUILTIN)


def parse_almanac(text, source):
    """Parse the named SRC almanac's layout-preserving text, page by page.

    Column starts come from each page's heading. Wrapped cells are joined;
    other layouts fail closed rather than inventing code descriptions.
    Source is a local filename and the physical PDF page, not an IBM citation.
    """
    entries = []
    for page, content in enumerate(text.split("\f"), 1):
        columns = None
        current = None
        def flush():
            if current is not None:
                code, meaning, action, evidence = current
                if meaning or action or evidence:
                    entries.append(Entry(code, " ".join(meaning), " ".join(action),
                                         f"{source}, PDF page {page}", "\n".join(evidence)))
        for line in content.splitlines():
            if HEADER.match(line):
                flush()
                current = None
                columns = (line.index("Meaning"), line.index("Action"), line.index("First"))
                continue
            if columns is None:
                continue
            m = ROW.match(line)
            if m:
                flush()
                current = (m.group(1).upper(), [], [], [])
            elif line.strip() and not line[:columns[0]].isspace():
                flush()
                current = None
            if current is not None:
                a, b, c = columns
                # Ignore headings, blank lines and the centered page number.
                if not line.strip() or line.strip().isdigit():
                    continue
                meaning = line[a:b].strip()
                action = line[b:c].strip()
                if meaning and not meaning.isdigit():
                    current[1].append(meaning)
                if action and not action.isdigit():
                    current[2].append(action)
                evidence = line[c:].strip()
                if evidence:
                    current[3].append(evidence)
        flush()
    index = Index(entries)
    if not index.count:
        raise ValueError("No SRC table rows found; select the layout-compatible SRC almanac PDF.")
    return index


def extract_pdf(path):
    executable = shutil.which("pdftotext")
    if not executable:
        raise ValueError("Install Poppler's pdftotext (Ubuntu: sudo apt install poppler-utils).")
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise ValueError("Reference PDF not found")
    result = subprocess.run([executable, "-layout", str(path), "-"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if result.returncode:
        raise ValueError("Could not extract local PDF: " + result.stderr.strip()[:1000])
    return result.stdout


def load_pdf(path):
    return parse_almanac(extract_pdf(path), Path(path).name)


def format_lookup(code, index=None, context=None):
    code = normalize(code)
    lines = [code, ""]
    if code[0] in "ABCD":
        lines.append({"A": "Attention / operator or service action",
                      "B": "Failure / diagnostic event",
                      "C": "IPL progress / status",
                      "D": "Dump or power-down status"}[code[0]]
                     + " (general class; exact context and release matter)")
    context = context or Context()
    lines.extend(["", "Selected context: " + " / ".join(
        value or "Unknown" for value in (context.release, context.model, context.machine_type, context.platform)),
        "VM target release and configured hardware are not proof of the release that posted this log."])
    entries = (index.lookup(code) if index else [])
    guide = GUIDE.lookup(code)
    combined = ranked([*entries, *guide], context)
    if combined:
        for number, entry in enumerate(combined, 1):
            _, _, assessment = applicability(entry, context)
            lines.extend(["", f"REFERENCE {number} — {assessment}",
                          entry.code + (" (family match)" if "X" in entry.code else ""),
                          entry.meaning or "Meaning not recorded"])
            if entry.action:
                lines.append("Check: " + entry.action)
            for label, values in (("OS release", entry.releases), ("Model", entry.models),
                                  ("Machine type", entry.machine_types), ("Platform", entry.platforms)):
                if values:
                    lines.append(label + ": " + ", ".join(values))
            if entry.kind == "category":
                lines.append("Category summary, not a complete diagnostic procedure.")
            if entry.note:
                lines.append(entry.note)
            if entry.evidence:
                lines.extend(["Almanac evidence (first / last / seen in / posted by / source keys):", entry.evidence])
            lines.append("Source: " + entry.source + (" — " + entry.locator if entry.locator else ""))
    else:
        lines.extend(["", "No exact or family description in the loaded reference.",
                      "Check the release-specific service documentation and preceding log messages."])
    if index is not None and hasattr(index, "page_matches"):
        hits = index.page_matches(code)
        if hits:
            lines.extend(["", "LOCAL DOCUMENT SEARCH — literal code mentions, not verified meanings"])
            for path, pages in hits:
                lines.append(Path(path).name + " — PDF pages " + ", ".join(map(str, pages)))
    lines.extend(["", "Descriptions are reference information, not a diagnosis.",
                  "Use the matching OS/400 release and hardware context before taking action."])
    return "\n".join(lines)


# Local documents are not authoritative catalog entries. Exact full-code
# mentions provide page navigation only, never inferred diagnostic meanings.
class DocumentIndex:
    def __init__(self, path, text):
        self.path = str(Path(path).resolve())
        self.title = Path(path).stem
        self.pages = {}
        self.almanac = Index()
        try:
            self.almanac = parse_almanac(text, self.title)
        except ValueError:
            pass
        for number, page in enumerate(text.split("\f"), 1):
            for match in WORD.finditer(page):
                code = normalize(match.group())
                # Exclude obvious all-numeric values and arbitrary hex without
                # a conventional SRC class. Other formats need curated parsers.
                if code[0] not in "ABCD":
                    continue
                self.pages.setdefault(code, set()).add(number)
        self.count = self.almanac.count
        self.has_text = bool(text.strip())

    def lookup(self, code):
        return self.almanac.lookup(code)

    def references(self, code):
        return sorted(self.pages.get(normalize(code), ()))


def load_document(path):
    return DocumentIndex(path, extract_pdf(path))


def document_paths(saved, legacy=""):
    # QSettings may return a string for a single path or a list for many.
    if isinstance(saved, str):
        saved = [saved] if saved else []
    if not isinstance(saved, (list, tuple)):
        saved = []
    paths = []
    for path in [*saved, legacy]:
        if isinstance(path, str) and path:
            normalized = str(Path(path).expanduser().resolve())
            if normalized not in paths:
                paths.append(normalized)
    return paths


class ReferenceLibrary:
    def __init__(self, paths=()):
        self.paths = document_paths(paths)
        self.indexes = {}
        self.errors = {}

    def add(self, paths):
        self.paths = document_paths([*self.paths, *paths])

    def remove(self, path):
        self.paths.remove(path)
        self.indexes.pop(path, None)
        self.errors.pop(path, None)

    def lookup(self, code):
        return [entry for path in self.paths if path in self.indexes and Path(path).is_file()
                for entry in self.indexes[path].lookup(code)]

    def page_matches(self, code):
        return [(path, self.indexes[path].references(code)) for path in self.paths
                if path in self.indexes and Path(path).is_file() and self.indexes[path].references(code)]
