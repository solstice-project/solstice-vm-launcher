# Native macOS installation (without Homebrew)

This guide records a successful native build of Solstice and em34xx and a
successful launch of Solstice VM Manager on an Intel Mac running macOS Tahoe
26.7.3 on 2026-12-06. No source patches, Linux VM, or Homebrew packages were
needed for this installation. Homebrew was present but its Intel support
warning and permissions error prompted use of independent tool distributions.

This guide includes the original Intel Tahoe build notes and the v0.2.0 guided installer. Fresh installation, automatic Solstice compilation and live tape changes were explicitly confirmed on an Intel MacBook, and the maintainer completed integrated macOS acceptance testing. Automated checks pass on Intel and Apple silicon. Full Apple silicon guest operation, specific guest releases and network entitlements are not guaranteed; Linux remains the primary fully featured host.

## 1. Check the development environment

The example commands use zsh, a normal user account, and source checkouts in
`~/src`. Python 3.12.2 and Git 2.52.0 were present on the tested host.
Use Python 3.11 or later with a working venv module and a current Git client.
Repository access and authorized guest media and terminal ROMs are required
where applicable.

```sh
uname -m
sw_vers
python3 --version
git --version
xcode-select -p
xcrun --show-sdk-version
clang --version
```

A current OS does not guarantee a current SDK. The original installation had
the macOS 10.15.4 SDK and Apple Clang 11.0.3 even though the OS was Tahoe.
Solstice's macOS vmnet bridge consequently failed to compile with undeclared
identifiers:

- `vmnet_network_identifier_key`
- `vmnet_host_ip_address_key`
- `vmnet_host_subnet_mask_key`

Install suitable current Apple Command Line Tools for the host OS (the Xcode
26 generation supports Intel hosts). Use Software Update, or download the
matching Command Line Tools package from
[Apple Developer Downloads](https://developer.apple.com/download/all/).
Full Xcode is not necessary for the tested build.

If the tools are missing, `xcode-select --install` requests installation.
If an obsolete installation with a missing package receipt prevents an update,
preserve it before replacing it; do not remove an active or shared toolchain
indiscriminately. Select the new tools after installation if necessary.

Verify the active SDK:

```sh
xcrun --show-sdk-version
clang --version
grep -nE 'vmnet_network_identifier_key|vmnet_host_ip_address_key|vmnet_host_subnet_mask_key' \
  "$(xcrun --show-sdk-path)/System/Library/Frameworks/vmnet.framework/Headers/vmnet.h"
```

Updating the Apple tools resolved the observed Solstice build failure. Do not
substitute unrelated vmnet constants or disable networking merely to work
around an obsolete SDK.

## 2. Install Rust and build Solstice

For guided installation choose **Install and build Solstice** in first-run setup. Follow the prerequisite report and recheck after installing tools. The manual build below is optional. See [update and rollback checks](MAC_builds.md).

Use [Rustup](https://rustup.rs/) rather than a package manager:

```sh
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
source "$HOME/.cargo/env"
rustc --version
cargo --version
rustup show
```

On Intel, the native host should be `x86_64-apple-darwin`. Rust 1.100.1
was used in the observed build.

```sh
mkdir -p ~/src
cd ~/src
git clone https://github.com/solstice-project/solstice.git
cd solstice/crates
cargo build --release --locked -p solstice
./target/release/solstice --help
```

On Solstice 0.6.1 or newer source that provides the separate hardware panel,
build it alongside the selected emulator with
`cargo build --release --locked -p solstice-as400-panel`. The launcher
discovers the sibling executable; the handoff uses the existing local
machine directory and does not start another emulator.

If retrying after correcting an outdated SDK, `cargo clean` in the crates
workspace can remove stale build products (this is not necessary for a fresh
checkout). Retain the source revision for reproducibility:

```sh
git rev-parse HEAD
file target/release/solstice
```

The executable is at `~/src/solstice/crates/target/release/solstice`.

## 3. Install and launch Solstice VM Manager

The shared installer supports macOS command-line installation without Homebrew or sudo. It checks Python 3.11+ and creates or reuses the checkout-local environment, synchronizes GUI requirements, and installs the `solstice-vm-manager` command in `~/.local/bin`. When using zsh and the directory is not on PATH, it offers to update your shell configuration with your approval.

```sh
cd ~/src
git clone https://github.com/solstice-project/solstice-vm-launcher.git
cd solstice-vm-launcher
./install.sh
solstice-vm-manager
```

If PATH was just configured, open a new terminal or run `export PATH="$PATH:$HOME/.local/bin"` in the current terminal. Alternatively, launch with `~/.local/bin/solstice-vm-manager` or `.venv/bin/python launch.py` from the checkout. For an existing installation, rerun `./install.sh` or `solstice-vm-manager --repair` to install missing GUI dependencies without recreating the environment. Open `~/Applications/Solstice VM Manager.app` from Finder, Spotlight or the Dock. Keep the checkout in place. The installer also installs the macOS-only Cocoa bridge for the native menu name and application icon. If the launcher still appears as Python, rerun repair and restart it; the GUI remains usable if native branding is unavailable. See [bundle verification and repair](MAC_bundle.md).

In Settings, use the existing/manual emulator executable
`~/src/solstice/crates/target/release/solstice` (expand the home directory
if entering an absolute path). The default VM root is `~/solstice-vms`.
Choose the media library appropriate to the installation. Alternatively choose a managed build during setup. Use native Rust for the Mac architecture (aarch64-apple-darwin on Apple silicon).

The text launcher can be started with `python3 solstice_launcher.py`.

## 4. Install em34xx

The upstream [em34xx releases](https://github.com/cyberdotgent/em34xx/releases)
provide macOS universal applications (Intel and Apple silicon). This is the
simplest option if a released version is sufficient: extract the archive,
move `em34xx.app` to Applications and import authorized terminal ROMs using
the ROM manager. The prebuilt-release path was not tested in this installation.

For a source build, the native Cocoa frontend uses Apple's frameworks rather
than requiring a separate Qt installation. The source build also builds the
other configured programs and dependencies.

### CMake, Ninja and Meson

Install the universal macOS DMG from [CMake](https://cmake.org/download/),
placing `CMake.app` in Applications. CMake 4.5 was used in the observed
installation. Install Ninja and Meson in a dedicated Python environment,
not into the system Python:

```sh
python3 -m venv ~/.venvs/build-tools
~/.venvs/build-tools/bin/pip install ninja meson
export PATH="$HOME/.local/bin:$HOME/.venvs/build-tools/bin:/Applications/CMake.app/Contents/bin:$PATH"
cmake --version
ninja --version
meson --version
xcrun --find clang++
```

Persist the PATH export in `~/.zshrc` if desired; repeat the export in new
shells otherwise.

### pkg-config compatibility tool

SDL3 compiled successfully on the tested host but vcpkg could not package
it because `pkg-config` was missing. Build pkgconf in a user-owned prefix
instead of using Homebrew:

```sh
cd ~/src
curl -fLO https://github.com/pkgconf/pkgconf/releases/download/pkgconf-3.0.11/pkgconf-3.0.11.tar.gz
tar -xzf pkgconf-3.0.11.tar.gz
cd pkgconf-3.0.11
meson setup build --prefix="$HOME/.local" &&
meson compile -C build &&
meson install -C build
```

Check that the install succeeded. If there is not already a `pkg-config`
command in the chosen prefix, create its compatibility symlink:

```sh
if [ ! -e "$HOME/.local/bin/pkg-config" ] && [ ! -L "$HOME/.local/bin/pkg-config" ]; then
    ln -s "$HOME/.local/bin/pkgconf" "$HOME/.local/bin/pkg-config"
fi
export PKG_CONFIG="$HOME/.local/bin/pkg-config"
"$PKG_CONFIG" --version
```

vcpkg's program discovery honors `PKG_CONFIG` at the pinned revision below.
Using an explicit path also avoids relying on its default system search paths.

### vcpkg and em34xx source

The following vcpkg revision matches the em34xx manifest baseline used in
the observed installation. When building a different em34xx revision,
inspect its `vcpkg.json` and upstream instructions before choosing a baseline.
Keep an existing vcpkg checkout intact if used by another project; use a
separate directory in that case and adjust `VCPKG_ROOT`.

```sh
cd ~
git clone https://github.com/microsoft/vcpkg.git
cd vcpkg
git checkout 52d80838fb40c755b1615fbc9c7b994a33742a22
./bootstrap-vcpkg.sh -disableMetrics
export VCPKG_ROOT="$HOME/vcpkg"

cd ~/src
git clone https://github.com/cyberdotgent/em34xx.git
cd em34xx
cmake --preset release \
  -DCMAKE_MAKE_PROGRAM="$HOME/.venvs/build-tools/bin/ninja" \
  -DEM34XX_FRONTEND_COCOA=ON \
  && cmake --build --preset release --parallel 4
```

The `release` preset builds the host architecture; a universal build is
not necessary on a single Intel Mac. The explicit Ninja path avoids generator
discovery problems. Four jobs is an illustrative concurrency limit, not a
requirement.

For a failed CMake configure, inspect the vcpkg manifest log before trying
again:

```sh
tail -n 100 build/release/vcpkg-manifest-install.log
```

After fixing a missing dependency, use `cmake --fresh --preset release`
with the same options above. This resets CMake's configuration while allowing
vcpkg to reuse successfully installed/cached packages. Do not delete the
whole vcpkg checkout or change its pinned revision merely because a host
utility is missing. Do not invoke the build if configuration fails.

Once the build succeeds, these are suggested smoke tests (not yet recorded as
passed on the tested Intel host):

```sh
ctest --preset release -LE slow --output-on-failure
file build/release/em34xx.app/Contents/MacOS/em34xx
open build/release/em34xx.app
```

The app can be used from the build directory or copied to Applications.
Use the ROM manager to import authorized firmware; neither project supplies it.

## 5. Console integration and outstanding validation

On macOS, Solstice itself provides a terminal front panel instead of a
separate graphical window. For a running VM, open a separate Terminal window:

```sh
~/src/solstice/crates/target/release/solstice panel ~/solstice-vms/example-vm
```

Use `t` to load a tape and `q` to close the panel without stopping the VM.
The native CLI also supports `media DIR --tape load PATH` and `media DIR status`.
Only change media when the guest is ready. During the initial Intel test,
the manager showed “Running executable or session not verified” and disabled
live mounting. The manager now verifies the running macOS process using its kernel-reported
executable path and exact boot arguments, including custom or per-VM builds.
If it cannot verify the running process and session (for example, a terminal
boot with a relative VM path), live mounting remains disabled. The native
terminal panel remains available.

The native Cocoa frontend accepts an `.em34xx` profile file as a
command-line argument. If the app is installed in Applications, its actual
executable is `/Applications/em34xx.app/Contents/MacOS/em34xx`; otherwise
use the corresponding executable inside the build directory's app bundle.
Select that executable in the manager's Console / Terminal settings when
testing managed em34xx profiles. Do not select the app directory itself as
an executable.

The manager searches Applications, ~/Applications, ~/src/em34xx/build and its release directory, then PATH. Profiles use `~/Library/Application Support/em34xx/profiles` unless EM34XX_USER_DIR is set. See [console checks](MAC_console.md).

A manual first test can use an em34xx profile configured for a running
Solstice VM's loopback console host and port. Keep external network listeners
disabled unless required. Follow the manager's normal preflight, private
working media and orderly shutdown procedures.

| Item | Intel Tahoe observation |
| --- | --- |
| Launcher GUI startup | Passed |
| Solstice native build | Passed after Apple SDK update |
| em34xx native build | Passed after host build-tool installation |
| em34xx ROM import and console connection | Working console observed at LIC screen; unit test results not recorded |
| Guest IPL | D Manual IPL on B10 reached 1988 LIC console; full V1R1M2 installation not yet verified |
| Native terminal front panel | Working; tape changes available |
| Manager live media mounting | Passed on Intel MacBook: live tape mount and eject |
| Guest shutdown and optical media operations | Included in Intel acceptance checklist; native optical fixture tests pass; individual guest results not recorded |
| Automatic console integration and profile discovery | Implemented; native profile/focus fixtures pass |
| macOS networking (vmnet) and guest LAN/SNA | Configuration and cable-control tests pass; guest connectivity depends on upstream and authorization |
| Managed emulator build and update | Fresh managed build explicitly verified on Intel; full update/rollback across revisions not separately recorded |
| Process monitoring | Native counter tests pass |
| Managed QA and remote publishing | Linux-only |
| Native application bundle/installer | Intel integrated acceptance completed; native bundle fixture tests pass on both architectures |
| Apple silicon | Native automated checks passed; end-to-end guest acceptance pending |

No emulator source patches were needed for the reported builds. Exact successful source commit IDs, final SDK version and full test
logs were not captured in this report. Record them in subsequent validation
runs. The commands document the working procedure and the observed dependency
fixes; they are not a separately executed clean-room installer test.

## References

- [Solstice upstream](https://github.com/solstice-project/solstice)
- [em34xx upstream build instructions](https://github.com/cyberdotgent/em34xx)
- [em34xx Cocoa frontend](https://github.com/cyberdotgent/em34xx/blob/main/docs/frontend-cocoa.md)
- [pkgconf](https://github.com/pkgconf/pkgconf)
- [vcpkg](https://github.com/microsoft/vcpkg)
