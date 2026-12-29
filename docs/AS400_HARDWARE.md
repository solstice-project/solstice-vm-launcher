# AS/400 hardware configuration

These settings follow [Solstice 0.6.1](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/configuration.md) and earlier development builds. The wizard and editor validate proposed declarations with the selected executable. Older and customized builds can differ. Switching builds leaves existing declarations and disks in place.

## CISC main storage

| Model | Emulated main storage |
| --- | --- |
| B10 | 4–255 whole MB |
| A02 and F02 | 8–2040 MB, default 32 MB |
| D02 | 4, 8, 12 or 16 MB |
| F04 | 8, 12 or 16 MB |
| 9404-200 (Solstice 0.6.1+) | 8, 16 or 24 MB; default 16 MB |

A02 and F02 require up to eight equal-size cards. Each card holds at most 32 MB for totals through 256 MB, or 256 MB for larger totals. The total must divide exactly by the card count. Two 18 MB cards can present 36 MB and eight 255 MB cards can present 2040 MB. No allowable card combination presents 37 MB. The wizard lists common values and accepts typed entries. OS/400 V1 reserves disk space for a main-storage dump equal to main storage. Larger memory can require a larger load-source image. [Upstream main-storage guide](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/impi.md#main-store)

## Model 200 (Solstice 0.6.1)

Choose **V3R2 (Model 200)** in the installation wizard or select model 200 manually.
Feature 2030, MFIOP 917B-001, conventional 2661 workstation function and 6378-001
tape are the documented native configuration. The supported disks are 6602-030,
6606-030 (default) and 6607-030. Disk position 7 is reserved for the tape drive;
the wizard skips it automatically and the disk editor refuses new additions there.
The B10-only own-code MFIOP and workstation layouts do not apply. Upstream
documents only installation with temporary system-password grace; a permanent
authorized guest installation has not been verified. Existing V3R2 A02 defaults
remain unchanged. See [the upstream Model 200 guide](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/impi.md#the-9404-200).

## B10 disks

New B10 profiles offer two 6100-015 disks. Select one for a single-drive machine. Use explicit positions in the wizard or Disk operations for layouts with gaps. Each 6105-020 uses 625,356 sectors at 520 bytes, for a raw image of 325,185,120 bytes. Each drive has its own table, image and MFIOP resource position. The wizard uses the lowest declared position as the load source. The editor can change that selection.

| Physical location | MFIOP position guidance |
| --- | --- |
| 1 | Lower 1, upper 5 |
| 2 | Lower 2, upper 6 |
| 3 | Single drive at 3 |

IBM's 9404 Service Guide SY31-9051-2, page 1-116, is the reference cited upstream for location 1. IBM's product description places the #6106 dual drive in the first bay and identifies additional power and controller requirements for other arrangements. Position 6 and the location-3 single-drive guidance come from the project's hardware notes. These two mappings still need direct corroboration from the applicable service drawings. Solstice accepts resource positions 1–126. Upstream booted a V2R3M0 configuration at positions 1, 2, 3 and 5 with 6105-020 units at 1 and 5. [Upstream disk declarations](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/configuration.md#several-disk-units), [IBM 9404 B-model product description](https://www.infania.net/misc/as400/iseries_summary/9404-Bxx%20IBM%20AS400%20System%20Unit%20Model%20Bxx.html)

Preserve imported resource positions, serials and geometry. Disk operations can create a private sparse image or attach a private image with matching geometry. Detaching leaves the image on disk.

## B10 I/O mode and installation profiles

**High-level / stand-in** uses Solstice's I/O services and the conventional TN5250 console at `0.0`. **Native I/O / own-code** runs the 2507 MFIOP and, in the default cable layout, the 6140 workstation controller at card position 2.

~~~toml
[mfiop]
code = "own"

[twinax_controller."2"]
keymap = "mac"

[twinax_station."2.0.0"]
device = "3179-2"
port = 2325

[twinax_station."2.0.1"]
device = "5225-1"
~~~

The display at `2.0.0` uses plain Telnet. Cable printers have no display listener. Own-code 2507 machines have no launcher snapshot or resume workflow. When `[mfiop]` is undeclared, Solstice selects implicit own-code if `storage/panel-b10.rom` exists. The editor shows implicit mode and leaves it in place until an explicit selection. Changing the MFIOP mode or console topology can affect installed LIC.

Own-code profiles cover **V1R1**, **V2R1** and **V2R3**. Use compatible distribution or SAVSYS media and the B10 model-unique LIC tape containing `QFILEMCD.2508.B10`. Follow guest prompts for media changes. For V2, reload distribution media at `C6xx4307` and add the second disk via *Add All Disk Units to the System*. Retain the 5225-1 at `2.0.1`. Upstream observed a shutdown check stop when the resulting PRT01 device had no printer at that address. V1R2 remains an experimental stand-in profile. [Upstream installation procedure](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/impi.md)

### Independent workstation layouts

| Layout | Primary console | Additional display |
| --- | --- | --- |
| Conventional TN5250 | `0.0` over TN5250 | No native controller |
| Native 6140 primary | `2.0.0` over plain Telnet | Native cable at card 2 |
| Hybrid | `0.0` over TN5250 | Plain Telnet on a separate controller, such as `4.0.0` |

The 2507 MFIOP mode and the two optional firmware images are configured separately from the workstation layout. Solstice allows one native 6140. Card 2 replaces both the conventional console and any conventional printer declarations. Hybrid positions run from 3 through 15, with card 3 reserved whenever Ethernet is declared. These are Solstice chassis positions. Actual guest compatibility still depends on the LIC and installed devices. [Upstream controller rules](https://github.com/solstice-project/solstice/blob/v0.6.1/crates/solstice-system/src/config.rs)

The wizard's **B10 workstation layout** sets the primary and any hybrid display. For a stopped VM use **Hardware → Workstations → 6140 layout**. The guided editor converts stock addresses after review. Existing custom station and printer layouts can be edited in Advanced TOML. **Console** lists each available device, address, port and protocol when a VM has multiple displays. Automatic console launch uses the primary. Manual launches can leave both the TN5250 and plain Telnet windows open.

The hybrid layout can use `[mfiop] code = "own"` with both `rom = "image"` and `panel = "image"` while keeping `0.0` and adding a native display at `4.0.0`. The launcher validates this layout with the selected build. Fresh hybrid V2 installations remain unverified. Use the fully native B10 profile with the 5225-1 at `2.0.1` for the documented V2 installation and shutdown workflow.

## Optional firmware

| User-supplied image | Exact size | VM file | Configuration |
| --- | --- | --- | --- |
| 2507 MFIOP ROM | 64 KiB | `storage/mfiop-2507.rom` | `[mfiop] rom = "image"` |
| B10 panel firmware | 8 KiB | `storage/panel-b10.rom` | `[mfiop] panel = "image"` |

Solstice can stand in for both components. Leave the settings undeclared or select `"stand-in"` to use the built-in behavior. Add images in the local creation wizard or stopped-machine editor. The editor checks size, asks before replacing existing bytes and retains a backup. SSH hardware editing can select compatible images already on the remote VM. Whole-directory clone, import, private publication and backup copies retain firmware and persistent state such as `mfiop-2507.nvram` and `panel-2507.mem`. Keep IBM firmware private and use authorized hosts and copies. [Upstream MFIOP schema](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/configuration.md#the-schema)

## Panel and printer

Open the **Control Panel** workspace tab for Solstice's interactive terminal panel. For dedicated 2507 hardware keys, open **Power → B10 Panel** on a running own-code machine. Solstice reports the display, keylock and IPL type. Select Up, Select Down, Enter and Delayed Off send native panel keys. Use Manual for IPL-type selection and restricted functions. The launcher disables functions 03 (start IPL on a running machine) and 22 (main-storage dump) from this panel. Delayed Off requests guest power-down. Issue `PWRDWNSYS` in the plain Telnet console for normal operator-directed shutdown. Force Stop remains a separate emergency action. [Upstream control protocol](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/control.md)

Cable printers support 5225-1 and 3812-1 at three-part addresses. The viewer shows active paper in `printer.txt` and the presence of its `printer.scs` stream. Active paper can change and stays out of completed-job clearing. Upstream moves both files to a numbered pair after an idle interval or stop.

## Experimental 6152 communications and clock

In **Hardware → System → B10 MFIOP**, choose a disconnected line, UDP SDLC, embedded Meridian or legacy TCP supported by your build. Enter a numeric IPv4 or IPv6 endpoint; UDP local and optional peer endpoints are separate. Use **Hardware → Meridian / SNA** for embedded routes. Ethernet and TAP settings are separate. Line speed defaults to 9600 bps and accepts 600–19200. See [What's new](WHATS_NEW.md).

In **Hardware → System → Clock**, choose Host or Instructions and optionally set the clock rate and time-of-day start. TOD accepts `host`, an ISO date/time or `0x` units. Leaving fields blank uses upstream defaults. IMPI instruction mode uses instructions per guest second, default 1,000,000. Other clock modes use ticks per second, which must divide 4,096,000,000. Own-code `[mfiop] rate` sets card seconds per machine second and accepts 1–16, default 4. Guest `DLYJOB` timing still needs live verification. [Upstream clock schema](https://github.com/solstice-project/solstice/blob/v0.6.1/docs/configuration.md#the-schema)

### Plain Telnet terminal preferences

In launcher Settings, the console section contains independent plain Telnet preferences. Automatic selects GNOME Terminal if installed, otherwise xterm. GNOME uses its selected/default profile for fonts and colors, with 150% default zoom; xterm uses DejaVu Sans Mono at 16 points. Both default to 80 columns by 28 rows. The text launcher in an interactive terminal runs telnet directly. These preferences also apply to remote console launches. TN5250 settings are unchanged. The release advisory follows the actual model and I/O mode, including V1R1/V2R1/V2R3 B10 own-code combinations selected manually.
