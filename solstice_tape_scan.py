"""Read-only AS/400 media inventory from observed IBM tape labels.

The initial scanner identifies label evidence, not installability. It supports
standard padded SIMH TAP framing (the launcher's cartridge format). It never
reads or modifies guest disks, mounts cartridges, or writes tape images.
"""
from collections import defaultdict
from pathlib import Path
import os
import re
import struct

ERR = 0x80000000
EOM = 0xFFFFFFFF
GAP = 0xFFFFFFFE
MAX_RECORD = 0x00FFFFFF
LABEL_TYPES = {"VOL1", "HDR1", "HDR2", "EOF1", "EOF2", "EOV1", "EOV2"}
FULL = re.compile(r"Q(57[0-9]{2}[A-Z0-9]{3})(?:\.L([0-9]{4}))?\.([A-Z][0-9]{2})\Z")
DIST = re.compile(r"Q(57[0-9]{2}[A-Z0-9]{3})([0-9]{3})(M\.|[0-9]{2})([0-9]{2})([0-9]{2})\Z")
SHORT = re.compile(r"Q([A-Z0-9]{3})(?:\.L([0-9]{4}))?\.([A-Z][0-9]{2})\Z")
RELEASE = re.compile(r"Q(V[0-9]+R[0-9]+M[0-9]+)(?:\.L([0-9]{4}))?(?:\.[A-Z][0-9]{2})?\Z")
# Full product IDs only. A common suffix does not establish the same name
# across IBM product generations. See docs/TAPE_PRODUCT_CATALOG.md.
NAMES = {
    "5728SS1": "Operating System/400",
    "5728CB1": "COBOL/400",
    "5728RG1": "RPG/400",
    "5738BA1": "AS/400 BASIC",
    "5738CB1": "COBOL/400",
    "5738CX1": "SAA C/400",
    "5738CX2": "Integrated Language Environment C/400",
    "5738FT1": "SAA FORTRAN/400",
    "5738PC1": "PC Support/400",
    "5738PL1": "AS/400 PL/I",
    "5738PS1": "AS/400 Pascal",
    "5738PW1": "Application Development Tools/400",
    "5738QU1": "Query/400",
    "5738RG1": "RPG/400",
    "5738SS1": "Operating System/400",
    "5738ST1": "SAA Structured Query Language/400",
    "5738TC1": "TCP/IP Connectivity Utilities/400",
    "5763AF1": "Advanced Function Printing Utilities/400",
    "5763BR1": "Backup Recovery and Media Services/400",
    "5763CF1": "5738CF1 Point of Sale Communication Utility",
    "5763CM1": "Communications Utilities/400",
    "5763DCT": "Language Dictionaries/400",
    "5763DFH": "CICS/400",
    "5763DM1": "DataHub Support/400",
    "5763DP1": "DataPropagator Relational/400",
    "5763DS1": "AS/400 Business Graphics Utility",
    "5763FS1": "OSI File Services/400",
    "5763MS1": "OSI Message Services/400",
    "5763OS1": "OSI Communications Subsystem/400",
    "5763PD1": "APPLICATION PROGRAM DRIVER/400",
    "5763PS1": "AS/400 Pascal",
    "5763PW1": "Application Development ToolSet/400",
    "5763QU1": "Query/400",
    "5763RG1": "ILE RPG/400",
    "5763SS1": "Operating System/400",
    "5763ST1": "DB2/400 Query Manager and SQL Development Kit",
    "5763SV1": "ADSTAR Distributed Storage Manager for OS400",
    "5763TC1": "AS/400 TCP/IP Connectivity Utilities/400",
    "5763WP1": "OfficeVision/400",
    "5763XA1": "Client Access/400 Family - Base",
    "5763XB1": "Client Access/400 for DOS with Ext Memory",
    "5763XC1": "Client Access/400 for Windows 3.1",
    "5763XL1": "Client Access/400 for DOS",
    "5763XZ1": "LAN Server/400",
}


def decode_label(data):
    if len(data) != 80:
        return None
    for encoding in ("cp037", "ascii"):
        try:
            value = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if value[:4] in LABEL_TYPES and all(32 <= ord(c) <= 126 for c in value):
            return value
    return None


def _identity(label):
    return label[4:35]


def scan_tape(path):
    """Inspect one SIMH image; seek past payloads other than 80-byte records."""
    path = Path(path)
    report = {"path": str(path), "volumes": [], "files": [], "products": [],
              "releases": [], "languages": [], "warnings": [], "records": 0,
              "filemarks": 0, "suspect_records": 0, "eom": False}
    current = None
    phase = None
    volume = ""
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        while stream.tell() < before.st_size:
            offset = stream.tell()
            raw = stream.read(4)
            if len(raw) != 4:
                report["warnings"].append(f"Truncated marker at byte {offset}")
                break
            marker, = struct.unpack("<I", raw)
            if marker == EOM:
                report["eom"] = True
                if stream.tell() != before.st_size:
                    report["warnings"].append("Unexpected bytes after EOM")
                break
            if marker == GAP:
                report["warnings"].append(f"SIMH gap at byte {offset}")
                continue
            if marker == 0:
                report["filemarks"] += 1
                if phase == "header":
                    phase = "data"
                elif phase == "data":
                    phase = "trailer"
                elif phase == "trailer":
                    phase = None
                continue
            size = marker & ~ERR
            if not 0 < size <= MAX_RECORD:
                report["warnings"].append(f"Unsupported marker 0x{marker:08x} at byte {offset}")
                break
            if stream.tell() + size + (size % 2) + 4 > before.st_size:
                report["warnings"].append(f"Truncated record at byte {offset}")
                break
            data = stream.read(size) if size == 80 and not marker & ERR else None
            if data is None:
                stream.seek(size, os.SEEK_CUR)
            if size % 2:
                stream.read(1)
            if stream.read(4) != raw:
                report["warnings"].append(f"Record trailer mismatch at byte {offset}")
                break
            report["records"] += 1
            if marker & ERR:
                report["suspect_records"] += 1
            label = decode_label(data) if data is not None else None
            kind = label[:4] if label else None
            # A payload that resembles a label is not a new file header.
            if kind == "VOL1" and phase in (None, "trailer"):
                volume = label[4:10].strip()
                if volume and volume not in report["volumes"]:
                    report["volumes"].append(volume)
                current = None
                phase = None
            elif kind == "HDR1" and phase != "data":
                current = {"volume": volume, "identifier": label[4:21].strip(),
                           "sequence": label[31:35].strip(), "offset": offset,
                           "header": label, "records": 0, "bytes": 0,
                           "suspect": 0, "trailer": None, "issues": []}
                report["files"].append(current)
                phase = "header"
            elif current is not None and phase == "trailer" and kind in ("EOF1", "EOV1"):
                current["trailer"] = kind
                if _identity(label) != _identity(current["header"]):
                    current["issues"].append("header/trailer identity mismatch")
                count = label[54:60]
                if count.isdigit():
                    if int(count) != current["records"]:
                        current["issues"].append("declared/observed block count mismatch")
                else:
                    current["issues"].append("invalid trailer block count")
            elif current is not None and phase == "data":
                current["records"] += 1
                current["bytes"] += size
                current["suspect"] += bool(marker & ERR)
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("Tape image changed during scan; eject/stop writing and scan again")
    full_ids = defaultdict(set)
    for item in report["files"]:
        match = DIST.fullmatch(item["identifier"]) or FULL.fullmatch(item["identifier"])
        if match:
            full_ids[match[1][-3:]].add(match[1])
    products = {}
    releases, languages = set(), set()
    for item in report["files"]:
        if not item["trailer"]:
            item["issues"].append("no matching observed trailer")
        if item["trailer"] == "EOV1":
            item["issues"].append("continues on another volume")
        if item["suspect"]:
            item["issues"].append(f"{item['suspect']} flagged data record(s)")
        identifier = item["identifier"]
        release = RELEASE.fullmatch(identifier)
        if release:
            releases.add(release[1])
            if release[2]:
                languages.add(release[2])
            continue
        dist = DIST.fullmatch(identifier)
        details = {}
        if dist:
            code, release_code, kind, option, sequence = dist.groups()
            language = None
            component = kind + option + sequence
            # Keep raw codes: their interpretation is based on observed media,
            # not a verified universal IBM label specification.
            details = {"release_code": release_code, "component_type_code": kind,
                       "option_code": option, "component_sequence": sequence}
        else:
            match = FULL.fullmatch(identifier) or SHORT.fullmatch(identifier)
            if not match:
                continue
            code, language, component = match.groups()
        if len(code) == 7:
            key, evidence = code, "explicit full product ID"
        elif len(full_ids[code]) == 1:
            key, evidence = next(iter(full_ids[code])), "unique same-image suffix association"
        else:
            key, evidence = code, "short label only; full product ID unresolved"
        product = products.setdefault(key, {"id": key, "description": NAMES.get(key, ""),
                                             "explicit_id": len(key) == 7,
                                             "languages": set(), "files": [], "release_codes": set(),
                                             "option_codes": set(), "component_type_codes": set()})
        if dist:
            product["release_codes"].add(release_code)
            product["option_codes"].add(option)
            product["component_type_codes"].add(kind)
            evidence += "; structured distribution label"
        if language:
            languages.add(language)
            product["languages"].add(language)
        product["files"].append({"identifier": identifier, "offset": item["offset"],
                                 "component": component, "evidence": evidence, **details})
    for product in products.values():
        for field in ("languages", "release_codes", "option_codes", "component_type_codes"):
            product[field] = sorted(product[field])
    report["products"] = sorted(products.values(), key=lambda p: p["id"])
    report["releases"] = sorted(releases)
    report["languages"] = sorted(languages)
    return report


def format_report(report):
    lines = [report["path"], "",
             "Read-only IBM label inventory — not a restore or installation test.",
             "Volume(s): " + (", ".join(report["volumes"]) or "Not identified"),
             "Explicit release label(s): " + (", ".join(report["releases"]) or "Not identified"),
             "Language feature(s): " + (", ".join(report["languages"]) or "Not identified"),
             f"IBM files: {len(report['files'])} | Records: {report['records']} | Tape marks: {report['filemarks']}",
             f"Flagged records: {report['suspect_records']} | Explicit EOM: {'yes' if report['eom'] else 'not observed'}",
             "", f"LICENSED PROGRAM EVIDENCE ({len(report['products'])} identified groups)"]
    if not report["products"]:
        lines.append("No recognized product labels. This does not prove the tape contains no licensed programs.")
    for product in report["products"]:
        identity = product["id"] if product["explicit_id"] else product["id"] + " (full ID unknown)"
        lines.append(f"\n{identity}  {product['description']} ({len(product['files'])} files)")
        if product["languages"]:
            lines.append("  Language: " + ", ".join(product["languages"]))
        if product["release_codes"]:
            lines.append("  Release code(s): " + ", ".join(product["release_codes"]))
            lines.append("  Apparent option code(s): " + ", ".join(product["option_codes"]))
            lines.append("  Component type code(s): " + ", ".join(product["component_type_codes"]))
        for item in product["files"]:
            detail = (f" [release {item['release_code']}, type {item['component_type_code']}, "
                      f"option {item['option_code']}, sequence {item['component_sequence']}]"
                      if "release_code" in item else "")
            lines.append(f"  {item['identifier']} @ {item['offset']:,}{detail} — {item['evidence']}")
    lines.extend(["", "IBM FILE LABELS"])
    for item in report["files"]:
        lines.append(f"  {item['identifier']}  VOL {item['volume'] or '?'}  FILE {item['sequence'] or '?'}"
                     f"  {item['records']:,} records, {item['bytes']:,} bytes  @ {item['offset']:,}")
        for issue in item["issues"]:
            lines.append("    ! " + issue)
    if report["warnings"]:
        lines.extend(["", "SCAN WARNINGS (inventory may be incomplete)", *report["warnings"]])
    lines.extend(["", "Distribution label fields are shown as observed codes; option meanings, language mapping and installability are not verified."])
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = scan_tape(args.tape)
    print(json.dumps(result, indent=2) if args.json else format_report(result))
