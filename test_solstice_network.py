import subprocess
import unittest
from pathlib import Path
import tempfile
from unittest.mock import Mock, patch

import solstice_network as net


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.platform = patch("solstice_network.sys.platform", "linux")
        self.platform.start()
        self.addCleanup(self.platform.stop)

    def test_sysfs_retains_tap_when_optional_metadata_is_invalid(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, flags in (("tap0", "0x1002"), ("as400tap7", "0x1002"), ("tunnel", "0x1001")):
                link = root / name
                link.mkdir()
                (link / "flags").write_text("0x1")
                (link / "tun_flags").write_text(flags)
                (link / "owner").write_text("unavailable" if name == "as400tap7" else "1000")
            (root / "as400tap7" / "flags").unlink()
            (root / "tap9").mkdir()  # Name alone is not evidence of a TAP.
            links = net.links(root)
            self.assertEqual(links["tap0"], net.Link("tap0", "tap", True, owner=1000))
            self.assertEqual(links["as400tap7"], net.Link("as400tap7", "tap", False))
            self.assertEqual(links["tunnel"].kind, "tun")
            self.assertEqual(links["tap9"].kind, "other")

    def test_live_link_inventory_merges_taps_without_relying_on_sysfs(self):
        rows = [
            {"ifindex": 2, "ifname": "br-as400", "flags": ["UP"],
             "linkinfo": {"info_kind": "bridge"}},
            {"ifindex": 3, "ifname": "as400tap0", "flags": ["UP"], "master": 2,
             "linkinfo": {"info_kind": "tun", "info_data": {"type": "tap", "user": 1000}}},
            {"ifindex": 4, "ifname": "lab-link", "flags": [],
             "linkinfo": {"info_kind": "tun", "info_data": {"type": "tap"}}},
            {"ifindex": 5, "ifname": "tunnel0", "flags": ["UP"],
             "linkinfo": {"info_kind": "tun", "info_data": {"type": "tun"}}},
            {"ifindex": 6, "ifname": "tap-looking-eth", "flags": ["UP"]},
        ]
        with patch.object(net.Path, "iterdir", return_value=iter([])), \
                patch.object(net, "_ip_inventory", return_value=rows), \
                patch.object(net, "_ip_tuntap", return_value={"third-tap": ("tap", 1001)}):
            links = net.links()
        self.assertEqual({name for name, link in links.items() if link.kind == "tap"},
                         {"as400tap0", "lab-link", "third-tap"})
        self.assertEqual(links["as400tap0"], net.Link("as400tap0", "tap", True, "br-as400", 1000))
        self.assertFalse(links["lab-link"].up)
        self.assertEqual(links["third-tap"].owner, 1001)
        self.assertEqual(links["tunnel0"].kind, "tun")
        self.assertEqual(links["tap-looking-eth"].kind, "other")

    def test_tuntap_parser_accepts_arbitrary_names_and_distinguishes_tun(self):
        output = "tap0: tap persist user 1000\nas400tap2: tap vnet_hdr persist\nlab: tun persist user 1001\n"
        with patch.object(net, "trusted_binary", return_value="/usr/sbin/ip"), \
                patch.object(net.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")) as run:
            self.assertEqual(net._ip_tuntap(), {"tap0": ("tap", 1000), "as400tap2": ("tap", None),
                                               "lab": ("tun", 1001)})
        self.assertEqual(run.call_args.args[0], ["/usr/sbin/ip", "tuntap", "show"])

    def test_iproute2_unavailable_falls_back_to_sysfs(self):
        with patch.object(net, "trusted_binary", side_effect=ValueError("ip not installed")):
            self.assertEqual(net._ip_inventory(), [])
            self.assertEqual(net._ip_tuntap(), {})

    def test_system38_snapshot_compatibility_warning_is_conditional_and_read_only(self):
        with tempfile.TemporaryDirectory() as temp:
            vm = Path(temp).resolve()
            cfg = {"machine": {"model": "S38", "image": "s38"}}
            self.assertEqual(net.snapshot_compatibility_checks(vm, cfg), [])
            storage = vm / "storage"
            storage.mkdir()
            saved = storage / "resume.state"
            saved.write_bytes(b"synthetic state")
            checks = net.snapshot_compatibility_checks(vm, cfg)
            self.assertEqual(len(checks), 1)
            self.assertEqual(checks[0].status, "WARN")
            self.assertIn("0.6.0", checks[0].detail)
            self.assertIn("0.6.1", checks[0].detail)
            self.assertEqual(saved.read_bytes(), b"synthetic state")
            self.assertEqual(net.snapshot_compatibility_checks(vm, {"machine": {"model": "B10"}}), [])

    def test_system38_auxiliary_preflight_accepts_single_actuator_and_is_read_only(self):
        with tempfile.TemporaryDirectory() as temp:
            vm = Path(temp).resolve()
            (vm / "chassis.toml").write_text('[machine]\nmodel = "S38"\nimage = "s38"\n')
            storage = vm / "storage"
            storage.mkdir()
            (storage / "62PC1.img").touch()
            (storage / "3370-C0.img").touch()
            (storage / "3370-2-C9.img").write_bytes(b"existing guest data")
            before = {p.name: p.read_bytes() for p in storage.iterdir()}
            with patch("solstice_media_manager.machine_state", return_value="stopped"):
                checks = net.preflight(vm, "", ipl="50")
            disks = [c for c in checks if c.name == "System/38 auxiliary disk"]
            self.assertEqual([(c.status, c.detail) for c in disks],
                             [("OK", "storage/3370-2-C9.img"), ("OK", "storage/3370-C0.img")])
            self.assertEqual({p.name: p.read_bytes() for p in storage.iterdir()}, before)

    def test_system38_auxiliary_preflight_warns_about_conflicts(self):
        with tempfile.TemporaryDirectory() as temp:
            vm = Path(temp).resolve()
            storage = vm / "storage"
            storage.mkdir()
            for name in ("3370-C0.img", "3370-2-C1.img", "9332-C5.img"):
                (storage / name).touch()
            checks = net.system38_auxiliary_checks(vm)
            self.assertTrue(any(c.status == "WARN" and "both models" in c.detail for c in checks))
            self.assertTrue(any(c.status == "WARN" and "shares a string" in c.detail for c in checks))
            self.assertEqual(len(list(storage.iterdir())), 3)

    def test_mac_and_vmnet_mode_changes_preserve_adapter_and_custom_fields(self):
        self.assertIsNone(net.lan_mac(""))
        self.assertEqual(net.lan_mac("02:00:35:27:23:01"), "02:00:35:27:23:01")
        for invalid in ("00:00:00:00:00:00", "01:00:00:00:00:00", "02-00-35-27-23-01"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                net.lan_mac(invalid)
        current = {"type": "2617-001", "tap": "sol0", "create": True, "custom": True}
        with self.assertRaisesRegex(ValueError, "macOS"):
            net.vmnet_fields(current, "none", {})
        with patch.object(net.sys, "platform", "darwin"):
            self.assertEqual(net.vmnet_fields(current, "none", {}), {"mode": "none", "tap": None, "create": None})
            with self.assertRaisesRegex(ValueError, "network_id"):
                net.vmnet_fields(current, "host-only", {})
            for mode, values in (
                ("shared", {"host_address": "192.168.108.1/24", "dhcp_end": "192.168.108.100",
                            "guest_address": "192.168.108.101"}),
                ("host-only", {"host_address": "192.168.109.1/24", "guest_address": "192.168.109.2",
                               "network_id": "12345678-1234-1234-1234-123456789abc"}),
                ("bridged", {"guest_address": "192.168.1.50/24", "interface": "en0"}),
            ):
                with self.subTest(mode=mode):
                    self.assertEqual(net.vmnet_fields(current, mode, values),
                                     {"mode": mode, **values, "tap": None, "create": None})

    def test_live_cable_uses_running_build_and_rechecks_session(self):
        vm = Path("/fixture/vm")
        executable = "/fixture/solstice"
        help_ok = subprocess.CompletedProcess([], 0, "       solstice lan DIR down | up   (the LAN cable)", "")
        with patch("solstice_launcher.require_mutable") as guard, \
             patch("solstice_launcher.read_chassis", return_value={"lan": {"type": "2617-001", "tap": "sol0"}}), \
             patch("solstice_launcher.is_executable", return_value=True), \
             patch("solstice_media_manager.machine_state", return_value="running"), \
             patch("solstice_media_manager.current_media_session", return_value="current") as session, \
             patch("solstice_media_manager.running_executable", return_value=executable), \
             patch.object(net.subprocess, "run") as run:
            run.side_effect = [help_ok, subprocess.CompletedProcess([], 0, "LAN cable disconnected", "")]
            self.assertEqual(net.change_lan_cable({}, vm, False, "current"), "LAN cable disconnected")
            guard.assert_called_with(vm)
            self.assertEqual([call.args[0] for call in run.call_args_list],
                             [[executable, "--help"], [executable, "lan", str(vm), "down"]])
            run.reset_mock()
            run.side_effect = [subprocess.CompletedProcess([], 0, "no cable command", "")]
            with self.assertRaisesRegex(ValueError, "does not advertise"):
                net.change_lan_cable({}, vm, True, "current")
            self.assertEqual(run.call_count, 1)
            run.reset_mock()
            run.side_effect = [help_ok]
            session.side_effect = ["current", "restarted"]
            with self.assertRaisesRegex(ValueError, "session"):
                net.change_lan_cable({}, vm, True, "current")
            self.assertEqual(run.call_count, 1)

    def test_live_vmnet_cable_uses_tracked_macos_process(self):
        vm = Path("/fixture/vm")
        executable = "/fixture/solstice"
        process = Mock(args=[executable, "boot", str(vm)], **{"poll.return_value": None})
        with patch.object(net.sys, "platform", "darwin"), \
             patch("solstice_launcher.require_mutable"), \
             patch("solstice_launcher.read_chassis", return_value={"lan": {"type": "2723-001", "mode": "shared"}}), \
             patch("solstice_launcher.is_executable", return_value=True), \
             patch("solstice_media_manager.machine_state", return_value="running"), \
             patch("solstice_media_manager.current_media_session", return_value="current"), \
             patch.object(net.subprocess, "run", side_effect=[
                 subprocess.CompletedProcess([], 0, "       solstice lan DIR down | up", ""),
                 subprocess.CompletedProcess([], 1, "", "refused: no wire"),
             ]) as run:
            with self.assertRaisesRegex(ValueError, "verify"):
                net.change_lan_cable({}, vm, True, "current")
            run.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "no wire"):
                net.change_lan_cable({}, vm, True, "current", process=process)
            self.assertEqual(run.call_args.args[0], [executable, "lan", str(vm), "up"])

    def test_native_validator_rejects_old_build(self):
        with tempfile.TemporaryDirectory() as temp:
            vm = Path(temp).resolve()
            chassis = vm / "chassis.toml"
            chassis.write_text('[machine]\nmodel = "B10"\n')
            with patch("solstice_network.subprocess.run",
                       return_value=subprocess.CompletedProcess([], 2, "", "CISC model B10 rejected")) as run:
                check = net.native_chassis_check(vm, "/old/solstice")
            self.assertEqual(check.status, "ERROR")
            self.assertIn("B10 rejected", check.detail)
            self.assertEqual(run.call_args.args[0], ["/old/solstice", "config", "--config", str(chassis)])
            self.assertEqual(chassis.read_text(), '[machine]\nmodel = "B10"\n')

    def test_native_validator_accepts_and_handles_timeout(self):
        with patch("solstice_network.subprocess.run",
                   return_value=subprocess.CompletedProcess([], 0, "", "")):
            self.assertEqual(net.native_chassis_check(Path("/vm"), "/new/solstice").status, "OK")
        with patch("solstice_network.subprocess.run", side_effect=subprocess.TimeoutExpired([], 10)):
            self.assertEqual(net.native_chassis_check(Path("/vm"), "/new/solstice").status, "ERROR")

    def test_preflight_reports_native_rejection(self):
        with tempfile.TemporaryDirectory() as temp:
            vm = Path(temp).resolve()
            (vm / "chassis.toml").write_text('[machine]\nmodel = "B10"\n')
            rejected = net.Check("ERROR", "Native chassis", "B10 rejected")
            with patch("solstice_launcher.is_executable", return_value=True), \
                 patch("solstice_launcher.is_template", return_value=False), \
                 patch("solstice_media_manager.machine_state", return_value="stopped"), \
                 patch("solstice_launcher.console_port", return_value=2323), \
                 patch("solstice_launcher.port_is_available", return_value=True), \
                 patch("solstice_network.native_chassis_check", return_value=rejected) as native:
                checks = net.preflight(vm, "/old/solstice")
            native.assert_called_once_with(vm, "/old/solstice")
            self.assertIn(rejected, checks)

    def test_optical_preflight_uses_configured_drive(self):
        with tempfile.TemporaryDirectory() as temp:
            vm = Path(temp).resolve()
            disc = vm / "install.iso"
            disc.touch()
            cfg = {"machine": {"model": "D02"}, "optical": {"type": "6320-002"}}
            with patch("solstice_launcher.read_chassis", return_value=cfg), \
                 patch("solstice_launcher.is_executable", return_value=False), \
                 patch("solstice_launcher.is_template", return_value=False), \
                 patch("solstice_media_manager.machine_state", return_value="stopped"), \
                 patch("solstice_network.tap_checks", return_value=[]):
                checks = net.preflight(vm, "", ipl="D", cdrom=str(disc))
                self.assertEqual(next(c.status for c in checks if c.name == "Optical image"), "OK")
                cfg.pop("optical")
                checks = net.preflight(vm, "", ipl="D", cdrom=str(disc))
                self.assertEqual(next(c.status for c in checks if c.name == "Optical image"), "ERROR")

    def test_required_tap_and_disconnected(self):
        config = {"lan": {"tap": "as400tap0"}}
        self.assertEqual(net.tap_checks(config, {})[0].status, "ERROR")
        self.assertEqual(net.tap_checks({"lan": {"tap": ""}}, {})[0].status, "OK")
        config["lan"]["create"] = True
        self.assertEqual(net.tap_checks(config, {})[0].status, "WARN")

    def test_existing_link_kind_and_bridge(self):
        cfg = {"lan": {"tap": "testtap"}}
        inv = {"testtap": net.Link("testtap", "other", True)}
        self.assertEqual(net.tap_checks(cfg, inv)[0].status, "ERROR")
        inv["testtap"] = net.Link("testtap", "tap", False, "br-as400")
        checks = net.tap_checks(cfg, inv)
        self.assertIn("br-as400", checks[0].detail)
        self.assertEqual(checks[1].status, "WARN")

    def test_command_plan(self):
        inventory = {"br-as400": net.Link("br-as400", "bridge", True)}
        with patch("solstice_network.trusted_binary", side_effect=lambda n: "/usr/bin/" + n), \
             patch("solstice_network.os.geteuid", return_value=1000), \
             patch("solstice_network.os.getuid", return_value=1000):
            cmds = net.creation_commands("zstesttap987", "br-as400", inventory)
            batch = net.privileged_batch(cmds)
        self.assertEqual(cmds[2], ["/usr/bin/ip", "tuntap", "add", "dev", "zstesttap987", "mode", "tap", "user", "1000"])
        self.assertEqual(cmds[3][-4:], ["dev", "zstesttap987", "master", "br-as400"])
        self.assertEqual(cmds[4][-3:], ["dev", "zstesttap987", "up"])
        self.assertEqual(batch[:3], ["/usr/bin/pkexec", "/usr/bin/sh", "-c"])
        self.assertEqual(batch[3], "set -e\n" + net.command_preview(cmds))

    def test_persistent_profile(self):
        inventory = {"br-as400": net.Link("br-as400", "bridge", True)}
        bridge_id = "af988e33-38ad-4367-a60e-701339533a44"
        with patch("solstice_network.trusted_binary", side_effect=lambda n: "/usr/bin/" + n), \
             patch("solstice_network.os.getuid", return_value=1000):
            cmds = net.creation_commands("zstesttap987", "br-as400", inventory, persistent=True,
                                         profiles=[(bridge_id, "bridge", "br-as400", "")])
            self.assertIn("tun.owner", cmds[2])
            self.assertEqual(cmds[2][-4:], ["connection.master", bridge_id, "connection.slave-type", "bridge"])
            self.assertEqual(cmds[-1][3:6], ["connection", "up", "uuid"])
            self.assertIn("yes", cmds[2])
            with self.assertRaises(ValueError):
                net.creation_commands("zstesttap987", "br-as400", inventory, persistent=True, profiles=[])
            with self.assertRaises(ValueError):
                net.creation_commands("zstesttap987", "", {}, persistent=True,
                                      profiles=[(bridge_id, "tun", "", "zstesttap987")])

    def test_inactive_profiles_distinguish_tap_tun_and_live_links(self):
        rows = [(str(n), "tun", "--", f"as400tap{n}") for n in range(6)]
        rows += [("7", "tun", "", "tunnel"), ("8", "ethernet", "", "eth0")]
        live = {"as400tap0": net.Link("as400tap0", "tap", True),
                "as400tap5": net.Link("as400tap5", "tap", True)}
        with patch.object(net, "_nm_output", side_effect=lambda args: "1 (tun)" if args[-1] == "7" else "2 (tap)") as run:
            self.assertEqual(net.inactive_tap_profiles(live, rows),
                             {f"as400tap{n}": [str(n)] for n in range(1, 5)})
            self.assertEqual(run.call_count, 5)
        with patch.object(net, "nm_profiles", side_effect=ValueError("unavailable")):
            self.assertEqual(net.inactive_tap_profiles(live), {})

    def test_activation_requires_unique_inactive_profile_and_approval(self):
        key = "271fbf14-0223-59cf-85bf-310129ee59f9"
        name = "zstesttap987"
        with patch.object(net, "links", return_value={}), \
             patch.object(net, "trusted_binary", side_effect=lambda n: "/usr/bin/" + n), \
             patch.object(net, "inactive_tap_profiles", return_value={name: [key]}) as profiles:
            plan = net.activation_plan(name)
            self.assertEqual(plan.commands[-1], ["/usr/bin/nmcli", "--wait", "30", "connection", "up", "uuid", key])
            profiles.return_value = {name: [key, key]}
            with patch.object(net.subprocess, "run") as run, self.assertRaises(ValueError):
                net.activate_tap(plan)
            run.assert_not_called()
        with patch.object(net, "links", return_value={name: net.Link(name, "tap", True)}):
            with self.assertRaisesRegex(ValueError, "already exists"):
                net.activation_plan(name)

    def test_activation_executes_only_approved_commands_and_verifies_profile(self):
        name = "zstesttap987"
        key = "271fbf14-0223-59cf-85bf-310129ee59f9"
        plan = net.TapActivation(name, key, [["/usr/bin/nmcli", "connection", "up", "uuid", key]])
        with patch.object(net, "activation_plan", return_value=plan), \
             patch.object(net, "privileged_batch", return_value=["pkexec", "sh", "-c", "approved"]), \
             patch.object(net, "links", return_value={name: net.Link(name, "tap", True)}), \
             patch.object(net, "nm_profiles", return_value=[(key, "tun", name, name)]), \
             patch.object(net.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            self.assertIn("Activated existing", net.activate_tap(plan))
            run.assert_called_once()
            net.privileged_batch.assert_called_once_with(plan.commands)

    def test_temporary_creation_rejects_existing_profile(self):
        with patch.object(net, "trusted_binary", side_effect=lambda n: "/usr/bin/" + n):
            with self.assertRaisesRegex(ValueError, "profile already exists"):
                net.creation_commands("zstesttap987", inventory={}, profiles=[
                    ("271fbf14-0223-59cf-85bf-310129ee59f9", "tun", "", "zstesttap987")])

    def test_suggest_unused_tap(self):
        self.assertEqual(net.suggest_tap({"as400tap0": None}, ["as400tap1"]), "as400tap2")

    def test_reject_invalid_and_existing(self):
        inventory = {"eth0": net.Link("eth0", "other", True)}
        for name, bridge in [("eth0", ""), ("x;whoami", ""), ("zstesttap987", "eth0")]:
            with self.assertRaises(ValueError):
                net.creation_commands(name, bridge, inventory)

    def test_approval_required_and_cancelled_auth_stops(self):
        commands = [["/usr/bin/pkexec", "/usr/bin/ip", "first"], ["/usr/bin/pkexec", "/usr/bin/ip", "second"]]
        with patch("solstice_network.creation_commands", return_value=commands), \
             patch("solstice_network.subprocess.run", return_value=subprocess.CompletedProcess([], 126, "", "Cancelled")) as run:
            with self.assertRaises(ValueError):
                net.create_tap("testtap", approved_commands=[])
            run.assert_not_called()
            with patch("solstice_network.privileged_batch", return_value=["pkexec", "sh", "-c", "batch"]), \
                 self.assertRaisesRegex(RuntimeError, "provisioning stopped"):
                net.create_tap("testtap", approved_commands=commands)
            self.assertEqual(run.call_count, 1)

    def test_success_only_one_privileged_invocation(self):
        commands = [["/usr/bin/ip", "add"], ["/usr/bin/ip", "up"]]
        with patch.object(net, "creation_commands", return_value=commands), \
             patch.object(net, "privileged_batch", return_value=["pkexec", "sh", "-c", "batch"]), \
             patch.object(net, "links", return_value={"testtap": net.Link("testtap", "tap", True, owner=1000)}), \
             patch.object(net.os, "getuid", return_value=1000), \
             patch.object(net.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            self.assertIn("Temporary", net.create_tap("testtap", approved_commands=commands))
            run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
