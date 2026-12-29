"""Focused AS/400 parity checks without an emulator boot or guest media."""
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from solstice_editor import HardwareEdit, printer_rows
import solstice_guest as guest
import solstice_hardware as hw
import solstice_import as vm_import
import solstice_launcher as core
import solstice_printer_output as printer_output
import solstice_qa_pack as qa_pack
import solstice_src as src


class AS400ParityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.vm = self.root / "b10"
        self.vm.mkdir()
        self.storage = self.vm / "storage"
        self.storage.mkdir()
        self.chassis = self.vm / "chassis.toml"

    def write_chassis(self, *, own_code=True, disks=None):
        self.chassis.write_text(hw.chassis("B10", 16, disks or {1: "6100-015", 5: "6105-020"},
                                           "6341-001", "3179-2", 2325, own_code=own_code,
                                           controller_position=2 if own_code else None))
        return core.read_chassis(self.vm)

    def test_cisc_main_store_cards_and_model_limits(self):
        for model in ("A02", "F02"):
            for memory in (8, 32, 36, 38, 256, 300, 1792, 2040):
                hw.validate_memory(model, memory)
            for memory in (7, 37, 257, 2039, 2041):
                with self.subTest(model=model, memory=memory), self.assertRaises(ValueError):
                    hw.validate_memory(model, memory)
        self.assertEqual(hw.storage_cards(36), (2, 18))
        self.assertEqual(hw.storage_cards(2040), (8, 255))
        self.assertEqual(hw.memory_default("A02"), 32)
        self.assertEqual(hw.memory_default("F02"), 32)
        hw.validate_memory("D02", 4)
        hw.validate_memory("F04", 12)
        for model, memory in (("B10", 256), ("D02", 10), ("F04", 4), ("F04", 32)):
            with self.assertRaises(ValueError):
                hw.validate_memory(model, memory)

    def test_model_200_catalog_defaults_and_reserved_position(self):
        defaults = hw.release_defaults("V3R2 (Model 200)")
        self.assertEqual((defaults["model"], defaults["memory"], defaults["disk"], defaults["tape"]),
                         ("200", 16, "6606-030", "6378-001"))
        self.assertEqual(hw.memory_default("200"), 16)
        self.assertEqual(hw.memory_presets("200"), (8, 16, 24))
        self.assertEqual(set(hw.disk_types("200")), {"6602-030", "6606-030", "6607-030"})
        cfg = tomllib.loads(hw.chassis("200", 16, ["6606-030"] * 7, "6378-001", "3179-2", 2325))
        self.assertEqual(cfg["machine"]["feature"], "2030")
        self.assertEqual(cfg["tape"]["type"], "6378-001")
        self.assertEqual(set(cfg["disk_unit"]), {"1", "2", "3", "4", "5", "6", "8"})
        self.assertTrue(cfg["disk_unit"]["1"]["load_source"])
        self.assertNotIn("mfiop", cfg)
        for memory, disks, tape in ((12, ["6606-030"], "6378-001"),
                                    (16, {7: "6606-030"}, "6378-001"),
                                    (16, ["6100-015"], "6378-001"),
                                    (16, ["6606-030"], "6341-001")):
            with self.subTest(memory=memory, disks=disks, tape=tape), self.assertRaises(ValueError):
                hw.chassis("200", memory, disks, tape, "3179-2", 2325)
        self.chassis.write_text(hw.chassis("200", 16, ["6606-030"], "6378-001", "3179-2", 2325))
        edit = HardwareEdit(self.vm, sys.executable)
        self.assertEqual(edit.disk_catalog(), hw.MODEL_200_DISKS)
        with self.assertRaisesRegex(ValueError, "position 7"):
            edit.add_disk(7, "6606-030", blank=True)
        edit.add_disk(8, "6602-030", blank=True)
        self.assertEqual(edit.config["disk_unit"]["8"]["type"], "6602-030")
        self.assertIn("grace", hw.release_selection_note("Manual", "200"))

    def test_noncontiguous_disks_and_private_raw_image(self):
        self.write_chassis(disks={1: "6100-015"})
        self.chassis.write_text(self.chassis.read_text().replace('load_source = true', 'load_source = true\nserial = "7654321"'))
        edit = HardwareEdit(self.vm, sys.executable)
        edit.add_disk(5, "6105-020", blank=True)
        self.assertEqual(edit.config["disk_unit"]["1"]["serial"], "7654321")
        self.assertEqual(set(edit.config["disk_unit"]), {"1", "5"})
        relative, size = next(iter(edit.blank.items()))
        self.assertEqual(size, 325_185_120)
        validator = subprocess.CompletedProcess([], 0, "accepted", "")
        with patch("solstice_editor.subprocess.run", return_value=validator):
            edit.commit()
        self.assertEqual((self.vm / relative).stat().st_size, size)
        single = self.write_chassis(disks={5: "6105-020"})
        self.assertTrue(single["disk_unit"]["5"]["load_source"])

    def test_own_code_chassis_and_round_trip(self):
        self.write_chassis(own_code=False)
        edit = HardwareEdit(self.vm, sys.executable)
        disk_units = edit.config["disk_unit"]
        edit.configure_mfiop("own")
        self.assertEqual(edit.config["mfiop"], {"code": "own"})
        self.assertEqual(hw.console_protocol(edit.config), "TN5250")
        self.assertNotIn("twinax_controller", edit.config)
        edit.configure_workstation(2)
        self.assertEqual(edit.config["twinax_station"]["2.0.0"]["port"], 2325)
        self.assertEqual(edit.config["twinax_station"]["2.0.1"], {"device": "5225-1"})
        self.assertEqual(edit.config["disk_unit"], disk_units)
        edit.set('twinax_controller."2"', "keymap", "private-map.toml")
        edit.set("mfiop", "rate", 8)
        edit.set("machine", "main_store", 255)
        self.assertEqual(edit.config["twinax_controller"]["2"], {"keymap": "private-map.toml"})
        self.assertEqual(edit.config["mfiop"], {"code": "own", "rate": 8})
        edit.configure_mfiop("stand-in")
        self.assertEqual(edit.config["twinax_station"]["2.0.1"], {"device": "5225-1"})

    def test_plain_console_bypasses_tn5250_clients_and_maps_import_port(self):
        cfg = self.write_chassis()
        self.assertEqual((hw.console_protocol(cfg), core.console_port(cfg)), ("Plain Telnet", 2325))
        settings = {"terminal": {"mode": "em34xx", "command": "em34xx", "auto_launch": True},
                    "plain_telnet": {"application": "xterm"}}
        with patch("solstice_launcher.console_executable", side_effect=["/bin/telnet", "/bin/xterm"]), \
             patch("solstice_launcher.em34xx_command") as em34xx, patch("solstice_launcher.subprocess.Popen") as popen:
            core.launch_terminal(self.vm, settings, check_ready=False)
        self.assertEqual(popen.call_args.args[0], ["/bin/xterm", "-fa", "DejaVu Sans Mono", "-fs", "16", "-geometry", "80x28",
                          "-T", "AS/400 Console", "-e", "/bin/telnet", "127.0.0.1", "2325"])
        em34xx.assert_not_called()
        with patch("solstice_launcher.port_is_available", return_value=True):
            ports = vm_import.map_ports(cfg, self.root, 2326)
        self.assertEqual(ports[0], vm_import.Port('twinax_station."2.0.0"', "port", 2325, 2326))
        self.assertEqual(hw.console_protocol(self.write_chassis(own_code=False)), "TN5250")

    def test_plain_terminal_auto_and_profile(self):
        with patch("solstice_launcher.shutil.which", return_value="/bin/gnome-terminal"), \
             patch("solstice_launcher.console_executable", side_effect=["/bin/telnet", "/bin/gnome-terminal"]):
            command = core.plain_telnet_command("127.0.0.1", 2325,
                settings={"plain_telnet": {"profile": "B10", "zoom": 175}})
        self.assertEqual(command, ["/bin/gnome-terminal", "--wait", "--window", "--title=AS/400 Console",
                                  "--geometry=80x28", "--zoom=1.75", "--profile=B10", "--",
                                  "/bin/telnet", "127.0.0.1", "2325"])
        with patch("solstice_launcher.console_executable", return_value="/bin/telnet"):
            self.assertEqual(core.plain_telnet_command("127.0.0.1", 2325, foreground=True),
                             ["/bin/telnet", "127.0.0.1", "2325"])

    def test_release_note_matches_actual_b10_mode(self):
        for version in ("V1R1", "V2R1", "V2R3"):
            self.assertEqual(hw.release_selection_note(version, "B10", True, 2),
                             hw.release_selection_note(version + " (B10 own-code)", "B10", True, 2))
        self.assertIn("Fresh hybrid V2 installations are unverified", hw.release_selection_note("V2R3", "B10", True, 4))
        self.assertIn("unverified", hw.release_selection_note("V2R3", "B10", False))
        self.assertNotIn("unverified", hw.release_selection_note("V2R3", "F04", False))

    def test_hybrid_display_selection_and_primary_auto_launch(self):
        self.chassis.write_text(hw.chassis("B10", 16, ["6100-015"], "6341-001", "3179-2", 2325,
                                           own_code=True, controller_position=4, cable_port=2326, cable_device="3196-A1"))
        primary, cable = hw.console_displays(core.read_chassis(self.vm))
        self.assertEqual(primary.label, "3179-2 · 0.0 · TCP 2325 · TN5250 · primary")
        self.assertEqual(cable.label, "3196-A1 · 4.0.0 · TCP 2326 · Plain Telnet")
        settings = {"terminal": {"mode": "em34xx", "command": "em34xx", "auto_launch": True}}
        with patch.object(core, "em34xx_command", return_value=["tn-client"]) as tn, \
             patch.object(core, "plain_telnet_command", return_value=["telnet-client"]) as telnet, \
             patch.object(core.subprocess, "Popen") as popen, patch.object(core, "wait_for_console", return_value=True) as ready:
            core.maybe_launch_terminal(self.vm, settings, object())
            tn.assert_called_once_with(settings["terminal"], "127.0.0.1", 2325, self.vm, "3179-2")
            self.assertEqual(ready.call_args.args[1], primary.port)
            core.launch_terminal(self.vm, settings, False, display=cable)
            telnet.assert_called_once_with("127.0.0.1", 2326, foreground=False, settings=settings)
            self.assertEqual([call.args[0] for call in popen.call_args_list], [["tn-client"], ["telnet-client"]])
            popen.return_value.terminate.assert_not_called()

    def test_hybrid_edit_keeps_mfiop_firmware_disks_and_custom_rows(self):
        self.write_chassis(own_code=False)
        edit = HardwareEdit(self.vm, sys.executable)
        edit.configure_mfiop("own")
        for key, (filename, size) in hw.FIRMWARE.items():
            (self.storage / filename).write_bytes(bytes(size))
            edit.set("mfiop", key, "image")
        disk_units = edit.config["disk_unit"]
        edit.configure_workstation(4, cable_port=2326, cable_device="3196-A1")
        self.assertEqual(edit.config["station"]["0.0"]["port"], 2325)
        self.assertEqual(edit.config["mfiop"], {"code": "own", "rom": "image", "panel": "image"})
        self.assertEqual(edit.config["disk_unit"], disk_units)
        edit.set('twinax_station."4.0.3"', "device", "3180-2")
        edit.set('twinax_station."4.0.3"', "port", 2327)
        before = edit.text
        with self.assertRaisesRegex(ValueError, "Custom 6140"):
            edit.configure_workstation(2)
        self.assertEqual(edit.text, before)
        self.assertEqual((self.storage / "panel-b10.rom").read_bytes(), bytes(8192))

    def test_native_controller_independent_of_stand_in_and_card_3_reserved_with_lan(self):
        args = ("B10", 16, ["6100-015"], "6341-001", "3179-2", 2325)
        cfg = tomllib.loads(hw.chassis(*args, controller_position=2))
        self.assertEqual(hw.mfiop_mode(cfg), "stand-in")
        self.assertEqual(hw.console_protocol(cfg), "Plain Telnet")
        with self.assertRaisesRegex(ValueError, "card position"):
            hw.chassis(*args, lan="", own_code=True, controller_position=3, cable_port=2326)
        with self.assertRaisesRegex(ValueError, "distinct TCP port"):
            hw.chassis(*args, own_code=True, controller_position=4, cable_port=2325)

    def test_2661_layouts_and_twx1_primary_skip_client_and_probe(self):
        for model in ("A02", "F02"):
            with self.subTest(model=model):
                args = (model, 32, [next(iter(hw.disk_types(model)))], hw.tape_types(model)[0], "3179-2", 2325)
                with self.assertRaisesRegex(ValueError, "card position"):
                    hw.chassis(*args, lan="", controller_position=3, cable_port=2326)
                self.chassis.write_text(hw.chassis(*args, controller_position=3, cable_port=2326))
                edit = HardwareEdit(self.vm, sys.executable)
                self.assertEqual([d.protocol for d in hw.console_displays(edit.config)], ["TN5250", "Plain Telnet"])
                edit.configure_workstation(2)
                self.assertEqual(hw.console_section(edit.config), ("twinax_station", "2.0.0"))
                self.assertFalse(edit.config.get("station"))
                edit.set('twinax_station."2.0.0"', "link", "twinax")
                with self.assertRaisesRegex(ValueError, "Custom 2661"):
                    edit.configure_workstation(None)
                self.chassis.write_text(edit.text)
                self.assertEqual(hw.console_displays(edit.config)[0].protocol, "TWX1")
                settings = {"terminal": {"mode": "em34xx", "auto_launch": True}}
                with patch.object(core, "console_reachable") as probe, \
                     patch.object(core, "wait_for_console") as ready, \
                     patch.object(core.subprocess, "Popen") as popen, patch("builtins.print"):
                    core.maybe_launch_terminal(self.vm, settings, object())
                    with self.assertRaisesRegex(ValueError, "TWX1.*127.0.0.1:2325"):
                        core.launch_terminal(self.vm, settings)
                probe.assert_not_called()
                ready.assert_not_called()
                popen.assert_not_called()

    def test_twx1_ipv6_console_displays_unambiguous_endpoint(self):
        self.write_chassis()
        edit = HardwareEdit(self.vm, sys.executable)
        edit.set("listen", "addresses", ["::1"])
        edit.set('twinax_station."2.0.0"', "link", "twinax")
        self.chassis.write_text(edit.text)
        with patch.object(core, "console_reachable") as probe:
            with self.assertRaisesRegex(ValueError, r"\[::1\]:2325"):
                core.launch_terminal(self.vm, {})
        probe.assert_not_called()
        self.assertEqual(hw.console_address("[2001:db8::1]", 2325), "[2001:db8::1]:2325")

    def test_cable_printer_editor_and_active_output(self):
        self.write_chassis()
        edit = HardwareEdit(self.vm, sys.executable)
        edit.configure_printer("2.1.1", "3812-1")
        self.assertEqual(edit.config["twinax_station"]["2.1.1"], {"device": "3812-1"})
        self.assertEqual(printer_rows(edit.config)["2.1.1"]["output"], "printers/2.1.1")
        self.chassis.write_text(edit.text)
        output = self.vm / "printers" / "2.1.1"
        output.mkdir(parents=True)
        (output / "printer.txt").write_text("Live paper")
        (output / "printer.scs").write_bytes(b"active")
        (output / "000001.txt").write_text("Previous job")
        (output / "000001.scs").write_bytes(b"complete")
        result = printer_output.snapshot(self.vm, "2.1.1")
        self.assertEqual(result["job"], "Active")
        self.assertTrue(result["jobs"][0]["active"])
        self.assertEqual(result["clearable_count"], 1)
        self.assertEqual(result["preview"]["text"], "Live paper")

    def test_firmware_import_validates_sizes_and_confirms_replacement(self):
        self.write_chassis()
        edit = HardwareEdit(self.vm, sys.executable)
        validator = subprocess.CompletedProcess([], 0, "accepted", "")
        for key, (filename, size) in hw.FIRMWARE.items():
            source = self.root / (key + ".src")
            source.write_bytes(b"0" * (size - 1))
            with self.assertRaisesRegex(ValueError, "exactly"):
                edit.stage_firmware(key, source)
            target = self.storage / filename
            target.write_bytes(b"x" * size)
            source.write_bytes(b"0" * size)
            with self.assertRaises(FileExistsError):
                edit.stage_firmware(key, source)
            edit.stage_firmware(key, source, replace=True)
            self.assertEqual(target.read_bytes(), b"x" * size)
            self.assertEqual(edit.config["mfiop"][key], "image")
            with patch("solstice_editor.subprocess.run", return_value=validator):
                edit.commit()
            self.assertEqual(target.read_bytes(), b"0" * size)
            self.assertEqual(next(self.storage.glob(filename + ".bak-*")).read_bytes(), b"x" * size)

    def test_sdlc_and_clock_round_trip(self):
        cfg = self.write_chassis()
        edit = HardwareEdit(self.vm, sys.executable)
        self.assertNotIn("clock", cfg)
        self.assertEqual(hw.sdlc_line("listen", "", 23800), "listen 127.0.0.1:23800")
        self.assertEqual(hw.sdlc_line("connect", "::1", 23801), "connect [::1]:23801")
        edit.set("mfiop", "line", hw.sdlc_line("listen", "", 23800))
        edit.set("mfiop", "line_speed", 19200)
        edit.set("clock", "source", "instructions")
        edit.set("clock", "tod_start", "2026-01-01")
        edit.set("clock", "rate", 1234567)
        edit.set("clock", "tod_start", None)
        actual = tomllib.loads(edit.text)
        self.assertEqual(actual["clock"], {"source": "instructions", "rate": 1234567})
        self.assertEqual(hw.listener_ports(actual), [2325, 23800])
        edit.set("mfiop", "line", "listen 127.0.0.1:2325")
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            edit.check_ports()

    def test_own_code_snapshot_and_resume_capability(self):
        cfg = self.write_chassis()
        self.assertFalse(hw.supports_resume(cfg, self.vm))
        target = guest.Target(self.vm, self.vm, "127.0.0.1", 2326, 2325, "")
        with self.assertRaisesRegex(guest.Refused, "snapshots and resume"):
            guest.control_request(target, "snapshot", panel=True)
        cfg = self.write_chassis(own_code=False)
        self.assertTrue(hw.supports_resume(cfg, self.vm))
        (self.storage / "panel-b10.rom").write_bytes(bytes(8192))
        self.assertEqual(hw.mfiop_mode(cfg, self.vm), "implicit-own")
        self.assertFalse(hw.supports_resume(cfg, self.vm))
        cfg["mfiop"] = {"code": "stand-in"}
        self.assertTrue(hw.supports_resume(cfg, self.vm))

    def test_panel_and_qa_metadata(self):
        self.write_chassis()
        target = guest.Target(self.vm, self.vm, "127.0.0.1", 2326, 0, "")
        info = {"state": "running", "keylock": "normal", "panel_display": "11     DEADBEEF"}
        with patch("solstice_guest.panel_status", return_value=info), patch("solstice_guest.control_request") as send:
            with self.assertRaises(guest.Refused):
                guest.panel_operation(target, "cpfunction", 24)
            guest.panel_operation(target, "keylock", "M")
            send.assert_called_once_with(target, "keylock", panel=True, position="manual")
        self.assertFalse(src.log_codes("MFIOP| serial A6005001"))
        self.assertEqual(src.log_codes("PANEL| step 5 fn11 C6004031 fn12 00000001")[0][2], "C6004031")
        pack = qa_pack.inspect('release V1R1\nmachine --own-code\ndisplay alt 2.0.3\n'
                               'phase 1 "boot"\n boot B N\n with alt\n end exit GUEST\n')
        self.assertEqual(pack.displays, [("alt", "2.0.3")])
        self.assertEqual(pack.phases[0].end, "exit GUEST")
