import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import solstice_macos_identity as identity


class IdentityTests(unittest.TestCase):
    def test_non_macos_does_not_import_cocoa(self):
        with patch.object(identity.sys, "platform", "linux"), \
             patch.dict(sys.modules, {"Foundation": None, "AppKit": None}), \
             patch.object(identity.LOG, "warning") as warn:
            identity.brand_process()
            identity.apply_icon("unused.icns")
        warn.assert_not_called()

    def test_process_and_mutable_bundle_names(self):
        process = Mock()
        info = Mock()
        localized = Mock()
        immutable = Mock()
        info.respondsToSelector_.return_value = True
        localized.respondsToSelector_.return_value = True
        immutable.respondsToSelector_.return_value = False
        bundle = Mock()
        bundle.infoDictionary.return_value = info
        bundle.localizedInfoDictionary.return_value = localized
        foundation = SimpleNamespace(
            NSProcessInfo=SimpleNamespace(processInfo=lambda: process),
            NSBundle=SimpleNamespace(mainBundle=lambda: bundle))
        with patch.object(identity.sys, "platform", "darwin"), \
             patch.dict(sys.modules, {"Foundation": foundation}):
            identity.brand_process()
            bundle.infoDictionary.return_value = immutable
            bundle.localizedInfoDictionary.return_value = None
            identity.brand_process()
        process.setProcessName_.assert_called_with(identity.APP_NAME)
        for dictionary in (info, localized):
            self.assertEqual(dictionary.setObject_forKey_.call_count, 2)
            for key in ("CFBundleName", "CFBundleDisplayName"):
                dictionary.setObject_forKey_.assert_any_call(identity.APP_NAME, key)
        immutable.setObject_forKey_.assert_not_called()

    def test_missing_bridge_is_nonfatal(self):
        with patch.object(identity.sys, "platform", "darwin"), \
             patch.dict(sys.modules, {"Foundation": None, "AppKit": None}), \
             self.assertLogs(identity.LOG, "WARNING") as logs:
            identity.brand_process()
            identity.apply_icon("unused.icns")
        self.assertIn("--repair", logs.output[0])

    def test_native_icon_sets_current_application(self):
        image = Mock()
        loader = Mock()
        loader.initWithContentsOfFile_.return_value = image
        app = Mock()
        appkit = SimpleNamespace(
            NSImage=SimpleNamespace(alloc=lambda: loader),
            NSApplication=SimpleNamespace(sharedApplication=lambda: app))
        with patch.object(identity.sys, "platform", "darwin"), \
             patch.dict(sys.modules, {"AppKit": appkit}):
            identity.apply_icon(Path("Solstice.icns"))
        loader.initWithContentsOfFile_.assert_called_once_with("Solstice.icns")
        app.setApplicationIconImage_.assert_called_once_with(image)

    @unittest.skipUnless(sys.platform == "darwin", "native macOS")
    def test_real_foundation_in_isolated_process(self):
        # Never rename the test runner itself. The installed native bridge
        # and mutable bundle metadata are exercised on both Mac architectures.
        code = """
import solstice_macos_identity as identity
from Foundation import NSBundle, NSProcessInfo
identity.brand_process()
assert NSProcessInfo.processInfo().processName() == identity.APP_NAME
bundle = NSBundle.mainBundle()
if bundle is not None:
    for info in (bundle.infoDictionary(), bundle.localizedInfoDictionary()):
        if info is not None and info.respondsToSelector_(b'setObject:forKey:'):
            for key in ('CFBundleName', 'CFBundleDisplayName'):
                assert info.objectForKey_(key) == identity.APP_NAME, key
from AppKit import NSImage
assert NSImage.alloc().initWithContentsOfFile_('solstice-manager.icns') is not None
"""
        subprocess.run([sys.executable, "-c", code], check=True,
                       cwd=Path(__file__).resolve().parent)


if __name__ == "__main__":
    unittest.main()
