import unittest
from unittest.mock import patch
from pathlib import Path
import sys


@unittest.skipUnless(sys.platform == "darwin", "native macOS")
class NativeTests(unittest.TestCase):
    def test_focus(self):
        import solstice_console_focus as f
        import solstice_launcher as c
        import os
        with patch.dict(os.environ, {"EM34XX_USER_DIR": ""}):
            self.assertEqual(c.em34xx_profile_dir(), Path.home().resolve() / "Library/Application Support/em34xx/profiles")
        with patch.object(f.media, "_darwin_pids", return_value=[1, 2]), patch.object(f.media, "_darwin_process_path", return_value=Path("/x")), patch.object(f.media, "_darwin_process_argv", return_value=[b"x", b"a"]), patch.object(f.subprocess, "run") as run:
            self.assertFalse(f.activate_mac(["/x", "a"])[0])
            self.assertEqual(f.mac_sessions(["/x", "b"]), [])
            run.assert_not_called()

    def test_repeat_open_returns_existing_pid(self):
        import tempfile
        import os
        import solstice_launcher as c
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"EM34XX_USER_DIR": tmp}):
            vm = Path(tmp)
            (vm / "chassis.toml").write_text('[station."0.0"]\ndevice = "3179-2"\nport = 2323\n')
            settings = {"terminal": c.em34xx_settings(sys.executable, True)}
            with patch("solstice_console_focus.mac_sessions", return_value=[123]), patch("solstice_console_focus.activate_mac", return_value=(True, "ok")), patch.object(c.subprocess, "Popen") as spawn:
                self.assertEqual(c.launch_terminal(vm, settings, check_ready=False).pid, 123)
                spawn.assert_not_called()
