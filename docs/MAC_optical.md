# Verify optical replacement and ordered media on macOS

Use a disposable guest with an optical drive and authorized images. With the guest ready, mount disc B, replace it with A, then eject. Verify live status after each operation. Queue B then A, check Previous and Next without wrapping, and restart Manager before another change. A changed session or executable must invalidate confirmation. Requires upstream live media status and load/eject support. Tests simulate the controller, not a guest.
