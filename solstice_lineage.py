"""Portable launcher metadata; never modifies guest storage or chassis."""
import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path
from uuid import uuid4

FILENAME = "vm-lineage.json"


def read(vm):
    path = vm / FILENAME
    if path.is_symlink():
        raise ValueError(f"Refusing symlink metadata: {path}")
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("id"), str) or not data["id"]:
        raise ValueError(f"Invalid lineage metadata: {path}")
    return data


def write(vm, data):
    path = vm / FILENAME
    if path.is_symlink():
        raise ValueError(f"Refusing symlink metadata: {path}")
    tmp = vm / (".lineage-" + uuid4().hex)
    try:
        with tmp.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def record(name, method="existing", **fields):
    return dict(schema=1, id=str(uuid4()), name=name, method=method,
                created_at=None if method == "existing" else datetime.now().astimezone().isoformat(),
                recorded_at=datetime.now().astimezone().isoformat(),
                confidence="unknown" if method == "existing" else "confirmed",
                parent_id=None, parent_name=None, notes="", **fields)


def ensure(vm):
    data = read(vm)
    if data is None:
        data = record(vm.name)
        write(vm, data)
    return data


def set_target_release(vm, release):
    """Operator-supplied catalog metadata only; does not establish installed OS."""
    release = release.strip().upper() if release else None
    if release in ("", "UNKNOWN"):
        release = None
    if release:
        import re
        if not re.fullmatch(r"V[0-9]+R[0-9]+(?:M[0-9]+)?", release):
            raise ValueError("Enter an OS/400 or IBM i release such as V3R1 or V4R4M0, or Unknown")
    data = read(vm) or record(vm.name)
    data["target_os400_release"] = release
    write(vm, data)
    return data


def clone_record(source, staged, target_name):
    parent = ensure(source)
    data = record(target_name, "clone")
    data.update(parent_id=parent["id"], parent_name=source.name,
                evidence="Launcher clone operation")
    # A clone starts with the source disk contents and its operator-assigned
    # target release. Keep this independent metadata, not proof of installed OS.
    if "target_os400_release" in parent:
        data["target_os400_release"] = parent["target_os400_release"]
    write(staged, data)


def new_record(staged, target_name, manifest):
    disks = manifest["disks"]
    method = "imported disks" if all(d["origin"] == "import" for d in disks) else (
        "blank installation" if all(d["origin"] == "blank" for d in disks) else "mixed disks")
    data = record(target_name, method)
    data.update(hardware_template=manifest["hardware_template"], disk_provenance=disks,
                evidence="Launcher creation manifest")
    write(staged, data)


def inventory(vms):
    return [(vm, read(vm)) for vm in vms]


def tree(vms, archived=()):
    rows = inventory(vms)
    counts = Counter(d["id"] for _, d in rows if d)
    unique = {d["id"]: (vm, d) for vm, d in rows if d and counts[d["id"]] == 1}
    children = {}
    roots = []
    for vm, d in rows:
        parent = d.get("parent_id") if d else None
        if d and counts[d["id"]] == 1 and parent in unique:
            children.setdefault(parent, []).append((vm, d))
        else:
            roots.append((vm, d))
    seen = set()
    lines = []
    hidden = set(archived)
    def visit(vm, d, depth=0):
        if vm in seen:
            lines.append("  " * depth + "[cycle: " + vm.name + "]")
            return
        seen.add(vm)
        status = d.get("confidence", "unknown") if d else "unknown"
        method = d.get("method", "existing") if d else "unregistered"
        extra = " [archived]" if vm in hidden else ""
        if d and counts[d["id"]] > 1:
            extra += " [duplicate ID]"
        if d and d.get("parent_id") and d["parent_id"] not in unique:
            extra += " [parent unavailable: " + str(d.get("parent_name")) + "]"
        lines.append("  " * depth + vm.name + f" ({method}, {status})" + extra)
        if d and counts[d["id"]] == 1:
            for child in children.get(d["id"], []):
                visit(*child, depth + 1)
    for row in roots:
        visit(*row)
    for row in rows:
        if row[0] not in seen:
            visit(*row)
    return "\n".join(lines)


def assign_parent(vm, parent, vms, confidence, evidence):
    if confidence not in {"confirmed", "inferred"} or not evidence.strip():
        raise ValueError("Confidence and supporting evidence are required")
    if vm == parent:
        raise ValueError("A VM cannot be its own parent")
    data = ensure(vm)
    ancestor = ensure(parent)
    rows = inventory(vms)
    ids = [d["id"] for _, d in rows if d]
    if len(ids) != len(set(ids)):
        raise ValueError("Resolve duplicate VM IDs before assigning ancestry")
    by_id = {d["id"]: d for _, d in rows if d}
    seen = {data["id"]}
    cursor = ancestor
    while cursor:
        if cursor["id"] in seen:
            raise ValueError("Parent relationship would create a cycle")
        seen.add(cursor["id"])
        cursor = by_id.get(cursor.get("parent_id"))
    if data.get("parent_id") or data.get("method") != "existing":
        raise ValueError("Existing recorded origin cannot be replaced by reconstruction")
    data.update(method="clone", parent_id=ancestor["id"], parent_name=parent.name,
                confidence=confidence, evidence=evidence)
    write(vm, data)


def migration_plan(vms, document):
    """Validate a name-based historical migration without writing anything."""
    if not isinstance(document, dict) or document.get("schema") != 1 or not isinstance(document.get("entries"), list):
        raise ValueError("Expected lineage migration schema 1")
    rows = inventory(vms)
    by_name = {vm.name: (vm, data) for vm, data in rows}
    ids = [data["id"] for _, data in rows if data]
    if len(ids) != len(set(ids)):
        raise ValueError("Resolve duplicate VM IDs before migration")
    id_names = {data["id"]: vm.name for vm, data in rows if data}
    edges = {vm.name: id_names.get(data.get("parent_id")) for vm, data in rows if data}
    result = []
    targets = set()
    for entry in document["entries"]:
        if not isinstance(entry, dict):
            raise ValueError("Invalid migration entry")
        name = entry.get("vm")
        parent = entry.get("parent")
        if not isinstance(name, str) or name in targets or (parent is not None and not isinstance(parent, str)):
            raise ValueError("Invalid or duplicate migration target")
        targets.add(name)
        if entry.get("confidence") not in {"confirmed", "inferred"} or not isinstance(entry.get("evidence"), str) or not entry["evidence"].strip():
            raise ValueError(f"{name}: confidence and evidence required")
        method = entry.get("method")
        if method not in {"clone", "imported disks", "assembled components", "historical disk origin"} or (method == "clone") != bool(parent):
            raise ValueError(f"{name}: invalid origin method or parent")
        components = entry.get("components", {})
        if not isinstance(components, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in components.items()):
            raise ValueError(f"{name}: invalid component provenance")
        if name not in by_name or (parent and parent not in by_name):
            result.append((entry, "missing VM or parent"))
            continue
        _, data = by_name[name]
        expected = dict(method=method, confidence=entry["confidence"], evidence=entry["evidence"],
                        parent_name=parent, component_provenance=components)
        if data and data.get("method") != "existing":
            same = all(data.get(k) == v for k, v in expected.items())
            if parent:
                parent_data = by_name[parent][1]
                same = same and parent_data is not None and data.get("parent_id") == parent_data["id"]
            else:
                same = same and not data.get("parent_id")
            result.append((entry, "already applied" if same else "conflicting recorded origin"))
            continue
        if data and data.get("parent_id"):
            result.append((entry, "conflicting recorded parent"))
            continue
        edges[name] = parent
        result.append((entry, "ready"))
    for name in edges:
        cursor = name
        seen = set()
        while cursor is not None:
            if cursor in seen:
                raise ValueError(f"Migration would contain a cycle at {cursor}")
            seen.add(cursor)
            cursor = edges.get(cursor)
    return result


def apply_migration(vms, document):
    plan = migration_plan(vms, document)
    by_name = {vm.name: vm for vm in vms}
    for entry, status in plan:
        if status != "ready":
            continue
        vm = by_name[entry["vm"]]
        parent = entry.get("parent")
        parent_data = ensure(by_name[parent]) if parent else None
        data = ensure(vm)
        data.update(method=entry["method"], confidence=entry["confidence"],
                    evidence=entry["evidence"], parent_name=parent,
                    parent_id=parent_data["id"] if parent_data else None,
                    component_provenance=entry.get("components", {}))
        write(vm, data)
    return plan


def menu_relationships(vms, archived=()):
    """Compact, read-only lineage summaries; bad metadata cannot block boot menus."""
    rows = []
    result = {}
    for vm in vms:
        try:
            rows.append((vm, read(vm)))
        except (OSError, ValueError, UnicodeError) as exc:
            result[vm] = [f"Lineage unavailable: {exc}"]
    counts = Counter(data["id"] for _, data in rows if data)
    by_id = {data["id"]: vm for vm, data in rows if data and counts[data["id"]] == 1}
    hidden = set(archived)
    by_name = {vm.name: vm for vm in vms}
    for vm, data in rows:
        if not data:
            continue
        lines = []
        confidence = data.get("confidence", "unknown")
        method = data.get("method", "existing")
        if counts[data["id"]] > 1:
            lines.append("Warning: duplicate VM identifier")
        parent_id = data.get("parent_id")
        if isinstance(parent_id, str) and parent_id:
            parent = by_id.get(parent_id)
            name = parent.name if parent else str(data.get("parent_name") or parent_id)
            status = " [archived]" if parent in hidden else (" [unresolved parent]" if parent is None else "")
            lines.append(f"Clone of {name}{status} [{confidence}]")
        elif method != "existing":
            lines.append(f"{str(method).capitalize()} [{confidence}]")
        components = data.get("component_provenance", {})
        if isinstance(components, dict):
            for component, source in components.items():
                source = str(source)
                archived_label = " [archived]" if by_name.get(source) in hidden else ""
                lines.append(f"{str(component).capitalize()}: {source}{archived_label}")
        if lines:
            result[vm] = lines
    return result


def menu_date(vm):
    """Return a date and its provenance without changing VM metadata."""
    def date_part(value):
        if not isinstance(value, str):
            return None
        try:
            return datetime.fromisoformat(value).date().isoformat()
        except ValueError:
            return None

    try:
        data = read(vm) or {}
        value = date_part(data.get("created_at"))
        if value:
            return f"created={value}"
    except (OSError, ValueError):
        pass
    try:
        manifest = json.loads((vm / "disk-import-manifest.json").read_text(encoding="utf-8"))
        if isinstance(manifest, dict):
            value = date_part(manifest.get("created_at"))
            if value:
                # A manifest copied into a clone may predate that VM.
                return f"manifest={value}"
    except (OSError, ValueError):
        pass
    import subprocess
    try:
        birth = getattr(vm.stat(), "st_birthtime", None)
        if birth is not None and birth > 0:
            return f"dir={datetime.fromtimestamp(birth).date().isoformat()}"
        # Linux stat exposes birth time even when Python's stat_result does not.
        import sys
        if sys.platform.startswith("linux"):
            proc = subprocess.run(["stat", "--format=%W", "--", str(vm)],
                                  capture_output=True, text=True, timeout=2)
            if proc.returncode == 0 and int(proc.stdout.strip()) > 0:
                return f"dir={datetime.fromtimestamp(int(proc.stdout.strip())).date().isoformat()}"
    except (OSError, ValueError, OverflowError, subprocess.SubprocessError):
        pass
    return "date=unknown"
