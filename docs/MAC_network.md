# Validate vmnet and reconnect live LAN controls on macOS

In Hardware select shared, host-only with a UUID, or bridged with an eligible interface. Run preflight and compare the guest static address and subnet. Check isolation for host-only, outbound traffic for shared and LAN reachability for bridged. Restart Manager during IPL and toggle the cable. Requires upstream vmnet authorization and a build advertising lan DIR down | up. Validation does not prove guest connectivity.
