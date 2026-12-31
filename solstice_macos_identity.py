"""Best-effort native macOS branding for the checkout-local Python GUI.

The .app wrapper execs the venv interpreter, so Cocoa may see Python's
bundle. Update only the current process's metadata, never Python's files
or its bundle identifier. Qt keeps its existing application/settings ID.
"""
import logging
from pathlib import Path
import sys

APP_NAME = "Solstice VM Manager"
LOG = logging.getLogger(__name__)


def brand_process():
    """Run before importing Qt/AppKit or constructing QApplication."""
    if sys.platform != "darwin":
        return
    try:
        from Foundation import NSBundle, NSProcessInfo

        NSProcessInfo.processInfo().setProcessName_(APP_NAME)
        bundle = NSBundle.mainBundle()
        # Foundation can expose a mutable in-memory info dictionary even
        # though the declared API returns NSDictionary. Do not assume that
        # it is mutable, or attempt to write the underlying Info.plist.
        if bundle is not None:
            for info in (bundle.infoDictionary(), bundle.localizedInfoDictionary()):
                if info is not None and info.respondsToSelector_(b"setObject:forKey:"):
                    for key in ("CFBundleName", "CFBundleDisplayName"):
                        info.setObject_forKey_(APP_NAME, key)
    except Exception as exc:
        # Native branding is cosmetic. An older offline checkout must
        # still start even if its optional Mac dependency is missing.
        LOG.warning("Could not set macOS application name: %s. "
                    "Run solstice-vm-manager --repair if needed.", exc)


def apply_icon(path):
    """Set the Dock/switcher icon after Qt has created the NSApplication."""
    if sys.platform != "darwin":
        return
    try:
        from AppKit import NSApplication, NSImage

        icon = NSImage.alloc().initWithContentsOfFile_(str(Path(path)))
        if icon is not None:
            NSApplication.sharedApplication().setApplicationIconImage_(icon)
    except Exception as exc:
        LOG.warning("Could not set native macOS application icon: %s", exc)
