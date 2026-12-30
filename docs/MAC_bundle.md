# Install a per-user macOS application with the Solstice icon

Run ./install.sh in a stable checkout. Open ~/Applications/Solstice VM Manager.app in Finder, pin it to the Dock and search in Spotlight after indexing. Check that the same inventory opens from the CLI. Quit and run solstice-vm-manager --repair, then reopen. This local wrapper uses the existing environment and requires the checkout to stay in place. It is not a signed or notarized distribution.
