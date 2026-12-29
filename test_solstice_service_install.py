import json
import shlex
import unittest

import solstice_service_install as service
import solstice_remote_hosts as hosts


class ServiceInstallTests(unittest.TestCase):
    def setUp(self):
        self.spec = {"root": "/home/user/solstice-vms", "name": "v4r5", "uid": 1000,
                     "username": "user", "group": "user", "home": "/home/user",
                     "executable": "/home/user/.local/bin/solstice",
                     "remote_sha256": "a" * 64, "final_chassis_sha256": "b" * 64,
                     "ports": [9500, 9501], "tap": "sol45", "bridge": "br-as400",
                     "enable": False, "start": False}

    def test_units_are_independent_and_restart_safe(self):
        units = service.render_units(self.spec)
        vm = units["solstice-v4r5.service"]
        tap = units["solstice-tap-v4r5.service"]
        self.assertIn("User=user", vm)
        self.assertIn("Restart=no", vm)
        self.assertIn("Requires=solstice-tap-v4r5.service", vm)
        self.assertIn("/tun_flags", tap)
        self.assertIn("/owner", tap)
        self.assertIn("/master -ef /sys/class/net/br-as400", tap)
        self.assertNotIn("flush", tap)
        self.assertNotIn("delete", tap)
        self.assertNotIn("solstice-v3r2.service", units)

    def test_unsafe_inputs_refused(self):
        for change in ({"name": "../bad"}, {"tap": "x;id"}, {"username": "root\n"},
                       {"executable": "/tmp/%n"}, {"uid": 0}, {"ports": [9500, 9500]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                service.render_units({**self.spec, **change})

    def test_one_interactive_sudo_and_fixed_program(self):
        profile = hosts.HostProfile("Lab", "user@host")
        command = service.install_command(profile, self.spec)
        self.assertIn("-t", command)
        self.assertIn("StrictHostKeyChecking=yes", command)
        remote = shlex.split(command[-1])
        self.assertEqual(remote[:4], ["sudo", "--", "/usr/bin/python3", "-c"])
        self.assertEqual(json.loads(remote[-1]), self.spec)
        compile(remote[-2], "<privileged>", "exec")
        compile(service.DISCOVER, "<discover>", "exec")
        self.assertIn("O_EXCL", remote[-2])

    def test_disconnected(self):
        self.assertEqual(len(service.render_units({**self.spec, "tap": "", "bridge": ""})), 1)


if __name__ == "__main__":
    unittest.main()
