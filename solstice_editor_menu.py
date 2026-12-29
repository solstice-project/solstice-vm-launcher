"""Text interface for the shared offline hardware editor."""
import tomllib
from pathlib import Path
import ipaddress
import subprocess

import solstice_hardware as hw
from solstice_editor import HardwareEdit, printer_rows, twinax_address


def hardware_menu(vm, executable, root):
    from solstice_launcher import ask, confirm
    edit = HardwareEdit(vm, executable, root)

    def pick(label, values, default=None, describe=str):
        values = list(values)
        for i, value in enumerate(values, 1):
            print(f"{i:2d}. {describe(value)}")
        fallback = str(values.index(default)+1) if default in values else ""
        answer = ask(label + " (B = back)", fallback)
        if answer.lower() == "b" or not answer:
            return None
        if not answer.isdecimal() or not 1 <= int(answer) <= len(values):
            raise ValueError("Invalid selection")
        return values[int(answer)-1]

    def disk_type():
        return pick("Disk type", edit.disk_catalog(), describe=lambda x: x + " | " + hw.disk_description(x))

    def address(cable=False):
        value = ask("Twinax address (e.g. 2.0.1; B = back)" if cable else
                    "Twinax address (e.g. 3.0; B = back)")
        return None if value.lower() == "b" else twinax_address(value)

    while True:
        config = edit.config
        machine = config.get("machine", {})
        model = machine.get("model", "?")
        risc = model == "150" or machine.get("image") == "risc-i-base"
        print("\nHardware editor —", vm.name, "(unsaved changes)" if edit.has_changes() else "")
        print(hw.MODEL_DESCRIPTIONS.get(model, model))
        print("1. Main storage:", machine.get("main_store"), "MB")
        print("2. Disk units:", len(config.get("disk_unit", {})))
        print("3. Tape drive:", config.get("tape", {}).get("type", "None"))
        print("4. Workstations / console")
        print("5. Printers")
        print("6. Ethernet / listen addresses")
        print("7. Logging / diagnostics")
        print("8. Advanced configuration key")
        print("9. Review staged chassis")
        if model == "B10":
            print("M. B10 MFIOP / firmware:", edit.mfiop_mode())
            print("W. B10 workstation controller layout")
        print("V. Validate   S. Apply   B. Cancel")
        action = ask("Selection").lower()
        if action in ("b", "q", ""):
            if not edit.has_changes() or confirm("Discard staged changes?"):
                return
            continue
        before = edit.text
        blanks = edit.blank.copy()
        firmware = edit.firmware.copy()
        try:
            if action == "1":
                sizes = hw.RISC_MEMORY if risc else hw.MODELS.get(model, (None, (), None, None))[1]
                if model in ("B10", "A02", "F02"):
                    print("Presets (MB):", ", ".join(map(str, hw.memory_presets(model))))
                    if model == "B10":
                        print(hw.B10_DUMP_WARNING)
                    value = ask("Main storage (whole MB; B = back)", str(machine.get("main_store")))
                    value = None if value.lower() == "b" else int(value)
                elif sizes:
                    value = pick("Main storage (MB)", sizes, machine.get("main_store"))
                else:
                    value = ask("Custom model RAM in MB (B = back)", str(machine.get("main_store", "")))
                    value = None if value.lower() == "b" else int(value)
                if value is not None:
                    hw.validate_memory(model, value)
                    edit.set("machine", "main_store", value)
            elif action == "2":
                if model == "B10":
                    print(hw.B10_LAYOUT)
                units = config.get("disk_unit", {})
                for n, disk in units.items():
                    unit = disk.get("type")
                    desc = hw.disk_description(unit) if unit in (hw.CISC_DISKS | hw.RISC_DISKS) else "custom geometry"
                    print(f"{n}: {unit} | {desc} | {disk.get('image')} | load source={disk.get('load_source', False)}")
                sub = ask("A=add blank, I=attach private image, D=detach, L=select load source, B=back").lower()
                if sub in ("a", "i"):
                    free = next((i for i in hw.disk_positions(model) if str(i) not in units), None)
                    if free is None:
                        raise ValueError("All disk unit numbers are occupied")
                    n = int(ask("Unused unit number", str(free)))
                    unit = disk_type()
                    if unit is not None:
                        path = ask("Relative image path inside VM", edit.suggest_blank_path(n) if sub == "a" else "")
                        if sub == "a":
                            print("New sparse raw disk only; existing disks will not be changed.")
                        edit.add_disk(n, unit, path, blank=sub == "a")
                elif sub == "d":
                    n = pick("Detach which unit? (image file retained)", units)
                    if n is not None and confirm("Detach unit " + n + " without deleting its image?"):
                        edit.detach_disk(n)
                elif sub == "l":
                    n = pick("Load source (may prevent IPL if incorrect)", units)
                    if n is not None and confirm("Change the declared load source?"):
                        edit.load_source(n)
            elif action == "3":
                options = ["6380-001", "None"] if risc else list(hw.tape_types(model))
                current = config.get("tape", {}).get("type", "None")
                value = pick("Tape drive", options, current, lambda x: x + " | " + hw.TAPE_DESCRIPTIONS[x])
                if value == "None":
                    if "tape" in config:
                        edit.remove("tape")
                    if "tape_controller" in config:
                        edit.remove("tape_controller")
                elif value:
                    edit.set("tape", "type", value)
                    if risc and "tape_controller" not in config:
                        edit.set("tape_controller", "type", "63A0-001")
            elif action == "4":
                stations = config.get("station", {})
                print(stations)
                print("Additional native twinax stations can be edited using advanced configuration.")
                sub = ask("E=edit/add display, D=remove display, B=back").lower()
                if sub in ("e", "d"):
                    addr = address()
                    if addr is None:
                        continue
                    section = 'station."' + addr + '"'
                    if sub == "d":
                        if addr not in stations:
                            raise ValueError("No display at that address")
                        if addr == "0.0" and not confirm("Remove system console?"):
                            continue
                        edit.remove(section)
                    else:
                        if not risc and addr != "0.0":
                            raise ValueError("Built-in CISC workstation function supports the primary display at 0.0")
                        if addr in config.get("printer", {}):
                            raise ValueError("Address occupied by printer")
                        value = pick("Display", hw.CONSOLES, stations.get(addr, {}).get("device"), hw.CONSOLE_DESCRIPTIONS.__getitem__)
                        if value:
                            from solstice_launcher import suggest_port
                            current = stations.get(addr, {}).get("port") or suggest_port(Path(root), 2325)
                            port = int(ask("TCP port", str(current)))
                            edit.set(section, "device", value)
                            edit.set(section, "port", port)
            elif action == "5":
                printers = printer_rows(config)
                cable = bool(config.get("twinax_controller"))
                print(printers)
                sub = ask("A=add/edit printer, M=change printer address, D=detach printer, B=back").lower()
                if sub == "m":
                    old = address(cable)
                    if old is None:
                        continue
                    if old not in printers:
                        raise ValueError("No printer at that address")
                    print("Enter the new printer address (existing output path is retained).")
                    new = address(cable)
                    if new is None:
                        continue
                    current = printers[old]
                    edit.configure_printer(new, current.get("device", "3812-1"),
                                           current.get("output", "printers/" + old), previous=old)
                elif sub in ("a", "d"):
                    addr = address(cable)
                    if addr is None:
                        continue
                    group = "twinax_station" if addr.count(".") == 2 else "printer"
                    section = group + '."' + addr + '"'
                    if sub == "d":
                        if addr not in printers:
                            raise ValueError("No printer at that address")
                        edit.remove(section)
                    else:
                        device = pick("Cable printer", hw.CABLE_PRINTERS,
                                      printers.get(addr, {}).get("device", "5225-1")) if addr.count(".") == 2 else "3812-1"
                        if device:
                            edit.configure_printer(addr, device, printers.get(addr, {}).get("output", "printers/" + addr),
                                                   previous=addr if addr in printers else None)
            elif action == "6":
                print("LAN:", config.get("lan", {}))
                print("Listen:", config.get("listen", {}))
                sub = ask("E=configure Ethernet TAP, D=detach LAN, L=listen address, B=back").lower()
                if sub == "e":
                    lan = config.get("lan", {})
                    if lan.get("mode") not in (None, "", "tap"):
                        raise ValueError("Existing non-TAP LAN: use advanced configuration")
                    device = ask("LAN type", lan.get("type", hw.lan_type(model)))
                    tap = ask("Existing host TAP interface (- = disconnected)", lan.get("tap", ""))
                    edit.set("lan", "type", device)
                    edit.set("lan", "tap", "" if tap == "-" else tap)
                elif sub == "d" and "lan" in config:
                    edit.remove("lan")
                elif sub == "l":
                    value = str(ipaddress.ip_address(ask("Bind address", "127.0.0.1")))
                    if value not in ("127.0.0.1", "::1") and not confirm("Console and control sockets may be accessible without authentication. Continue?"):
                        continue
                    edit.set("listen", "addresses", [value])
            elif action == "7":
                logs = config.get("log", {})
                print(logs)
                key = pick("Log setting", ["level", "trace", "wall_clock", "bus_trace", "sp_trace", "lan_trace", "keep_state_at_stop"])
                if key:
                    if key == "level":
                        value = pick("Log level", ["quiet", "verbose"], logs.get(key, "quiet"))
                    elif key == "lan_trace":
                        value = pick("LAN trace", ["silent", "quiet", "verbose"], logs.get(key, "quiet"))
                    else:
                        value = pick("Enabled", [True, False], logs.get(key, False))
                    if value is not None:
                        if key == "keep_state_at_stop" and value and not confirm("Saved memory can include guest passwords. Enable?"):
                            continue
                        edit.set("log", key, value)
            elif model == "B10" and action == "m":
                print(config.get("mfiop", {}))
                for key in hw.FIRMWARE:
                    print(edit.firmware_status(key, config.get("mfiop", {}).get(key) == "image"))
                sub = ask("O=own-code, H=stand-in, F=import optional firmware, B=back").lower()
                if sub in ("o", "h") and confirm("Change MFIOP mode? Installed LIC may require its existing topology."):
                    edit.configure_mfiop("own" if sub == "o" else "stand-in")
                elif sub == "f":
                    print("Firmware is optional. Solstice can stand in for both ROMs.")
                    key = pick("Firmware image", hw.FIRMWARE, describe=lambda k: hw.FIRMWARE[k][0])
                    if key:
                        source = ask("Firmware file path (B = back)")
                        if source.lower() != "b":
                            target = edit.firmware_target(key)
                            if not target.exists() or confirm("Replace " + target.name + "?"):
                                edit.stage_firmware(key, source, replace=target.exists())
            elif model == "B10" and action == "w":
                for display in hw.console_displays(config):
                    print(display.label)
                current = hw.workstation_position(config)
                layout = pick("Layout", hw.WORKSTATION_LAYOUTS,
                              hw.WORKSTATION_LAYOUTS[0 if current is None else 1 if current == 2 else 2])
                if layout is None:
                    continue
                card = None
                port = None
                device = "3179-2"
                if layout == hw.WORKSTATION_LAYOUTS[1]:
                    card = 2
                elif layout == hw.WORKSTATION_LAYOUTS[2]:
                    card = pick("Hybrid 6140 position", hw.controller_positions("lan" in config), current or 4)
                    if card is None:
                        continue
                    if card != current:
                        from solstice_launcher import suggest_port
                        port = int(ask("Additional display TCP port", str(suggest_port(Path(root), 2325))))
                        device = pick("Display", hw.CABLE_DISPLAYS, "3179-2")
                        if device is None:
                            continue
                if card != current and confirm("Change the workstation layout and review affected resource addresses?"):
                    edit.configure_workstation(card, cable_port=port, cable_device=device)
            elif action == "8":
                print("Advanced: model, processor feature and hardware identity changes can break installed LIC.")
                print("Disk attachment and load source are managed by the disk menu. Unknown custom keys are preserved.")
                section = ask("TOML section (without brackets; B=back)")
                if section.lower() == "b":
                    continue
                if section.split(".")[0] == "disk_unit":
                    raise ValueError("Use the disk menu for disk changes")
                key = ask("Key")
                entered = ask("New TOML literal (quote strings; '-' clears a key)")
                value = None if entered == "-" else tomllib.loads("value = " + entered + "\n")["value"]
                if section == "mfiop" and key == "line" and value:
                    kind, addr, _ = hw.sdlc_endpoint(value)
                    if kind in ("listen", "udp") and not ipaddress.ip_address(addr.strip("[]")).is_loopback and not confirm(
                            "Expose the 6152 endpoint beyond loopback?"):
                        continue
                if confirm("Stage this advanced change?"):
                    edit.set(section, key, value)
            elif action == "9":
                print(edit.diff() or "No chassis changes")
                print("New blank disk files:", edit.blank or "none")
                print("Firmware imports:", ", ".join(edit.firmware) or "none")
            elif action == "v":
                edit.validate()
                print("Selected Solstice build accepted the proposed chassis (not an IPL test).")
            elif action == "s":
                print(edit.diff() or "No chassis changes")
                print("New blank disk files:", edit.blank or "none")
                print("Firmware imports:", ", ".join(edit.firmware) or "none")
                if edit.has_changes() and confirm("Validate, back up and apply these changes?"):
                    backup = edit.commit()
                    print("Saved. Backup:", backup)
                    return
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            edit.text, edit.blank, edit.firmware = before, blanks, firmware
            print("Error:", exc)
