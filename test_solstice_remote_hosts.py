import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import solstice_remote_hosts as hosts


class RemoteHostTests(unittest.TestCase):
    def test_round_trip_and_command(self):
        profile = hosts.HostProfile("Lab", "user@solstice-server.example", vm_root="/home/user/VMs with spaces")
        self.assertEqual(hosts.HostProfile.from_record("Lab", profile.record()), profile)
        command = hosts.probe_command(profile)
        self.assertIn("BatchMode=yes", command)
        self.assertIn("StrictHostKeyChecking=yes", command)
        args = shlex.split(command[-1])
        self.assertEqual(args[:2], ["python3", "-c"])
        self.assertEqual(json.loads(args[-1]), profile.record())

    def test_validation(self):
        for values in ({"host": "-oProxyCommand=bad"}, {"vm_root": "relative"},
                       {"executable": "/bad\npath"}, {"bridge": "x;bad"},
                       {"port_start": 9600, "port_end": 9500}, {"service_mode": "bad"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                hosts.HostProfile(**({"name": "Lab", "host": "host"} | values))

    def test_probe_errors(self):
        profile = hosts.HostProfile("Lab", "host")
        with patch.object(hosts.shutil, "which", return_value="/usr/bin/ssh"), \
             patch.object(hosts.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "denied")):
            with self.assertRaisesRegex(RuntimeError, "denied"):
                hosts.probe(profile)
        with patch.object(hosts.shutil, "which", return_value="/usr/bin/ssh"), \
             patch.object(hosts.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "{}", "")):
            with self.assertRaisesRegex(RuntimeError, "invalid JSON"):
                hosts.probe(profile)

    def test_settings_merge_and_conflict(self):
        profile = hosts.HostProfile("Lab", "host")
        data = {"remote_hosts": {}, "other": "preserved"}
        hosts.update_profiles(data, {}, {"Lab": profile.record()})
        self.assertEqual(data["other"], "preserved")
        self.assertEqual(data["remote_hosts"]["Lab"], profile.record())
        with self.assertRaises(ValueError):
            hosts.update_profiles(data, {}, {})

    def test_remote_program_with_missing_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "absent"
            profile = hosts.HostProfile("Test", "localhost", vm_root=str(missing), executable=sys.executable)
            result = subprocess.run([sys.executable, "-c", hosts.REMOTE, json.dumps(profile.record())],
                                    capture_output=True, text=True, timeout=90, check=True)
            report = json.loads(result.stdout)
            self.assertFalse(missing.exists())
            self.assertFalse(report["vm_root"]["exists"])
            self.assertEqual(report["candidate_console_ports"], [])
            self.assertEqual(len(report["emulator"]["sha256"]), 64)
            self.assertIn("services", report)


if __name__ == "__main__":
    unittest.main()
