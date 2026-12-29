# SNA over Ethernet between two Solstice AS/400 VMs (V2R3 ↔ V3R1)

**Lab date:** 2026-11-14  
**Host:** `Linux lab host` (Ubuntu)  
**Status:** **Successful end-to-end test.** LLC2/SNA was established, an interactive `STRPASTHR` session reached the other AS/400, and a COBOL source member was transferred from **V2R3 to V3R1 using DDM**, then opened on V3R1 for verification.

This is a record of the actual two-VM experiment and a procedure for repeating it. We used the [Try-AS/400 guide to SNA over LAN](https://try-as400.pocnet.net/wiki/Networking_two_AS/400_over_LAN_with_SNA) as a starting point, with Solstice's emulated IBM **2617-001 Ethernet** adapters and Linux TAP interfaces. **No TCP/IP feature is needed on V2R3:** the AS/400s communicate using SNA APPN/APPC over IEEE 802.2 LLC on Ethernet.

> **Evidence labels:** This walkthrough preserves the observed test results, but VM names, host names, guest identities and destination member names have been generalized. The screen transcriptions and packet excerpts are edited for those identifiers; substitute your own actual values. Original screenshots and captures are not distributed here.

## 1. Topology and identities

```mermaid
flowchart TB
  V3["V3R1 · S1000002<br/>2617 MAC 02:00:00:00:26:17<br/>line ETH2617"]
  V2["V2R3 · S1000001<br/>2617 MAC 02:00:00:00:26:18<br/>line ETHSNA23"]
  T0["Linux as400tap0"]
  T1["Linux as400tap1"]
  B["Linux br-as400 · Layer 2 Ethernet bridge"]
  V3 --- T0 --- B
  V2 --- T1 --- B
```

| Setting | V2R3 | V3R1 |
| --- | --- | --- |
| VM directory | `~/solstice-vms/demo-v2r3-sna` | `~/solstice-vms/demo-v3r1-sna` |
| Correct clone source | Clean working V2R3 VM | **`demo-v3r1-lan-baseline`**, with working `ETH2617` line |
| Guest system / APPN control point | `S1000001` | `S1000002` |
| OS/400 TCP/IP | Not installed / not required | Present in source VM; not started for SNA |
| Model / processor | `D02` / `2584`, 16 MB | `D02` / `2584`, 16 MB |
| TN5250 console | `127.0.0.1:2328` | `127.0.0.1:2334` initially; a later session used `2332` |
| Emulated adapter | `2617-001` | `2617-001` |
| Linux TAP | `as400tap1` | `as400tap0` |
| Emulated Ethernet MAC | `02:00:00:00:26:18` | `02:00:00:00:26:17` |
| OS/400 communications resource | `LIN011` | `LIN011` |
| Ethernet line | `ETHSNA23` (created for this test) | `ETH2617` (existing in source VM) |
| Exchange ID (XID) | `05600001` | `05600002` |
| APPN network ID | `APPN` | `APPN` |
| APPN node type | `*ENDNODE` | Changed to `*NETNODE` |
| APPC controller | Autocreated/responding side (specific object name not yet verified) | `SNA23CTL` (explicitly created, **ACTIVE**) |

Use unique console ports, TAP names, and guest MAC addresses. Both VMs run on the **same host**; the bridge has no need for a physical Ethernet uplink, IP address, NAT, or a TCP/IP stack in the guests.

## 2. Clone the VMs and set chassis networking

1. **Shut down** the source VM before cloning; the launcher copies its disk images and service-processor state.
2. In the Solstice VM Launcher, clone the clean working V2R3 machine as `demo-v2r3-sna`. Our initial V2R3 clone had **no** `[lan]` section.
3. Clone **`demo-v3r1-lan-baseline`** as `demo-v3r1-sna`. Do **not** use the misleadingly named `demo-v3r1-unconfigured`: our first clone from that directory lacked the configured `ETH2617` line. See [troubleshooting](#wrong-v3r1-clone).
4. Assign distinct station ports (2328 and 2334 in our lab) and inspect the two `chassis.toml` files. Preserve all unrelated machine, disk, and tape settings from each clone.
5. With **both VMs stopped**, add/verify their LAN sections. Make a backup of each `chassis.toml` before editing.

V2R3 `~/solstice-vms/demo-v2r3-sna/chassis.toml`:

```toml
[station."0.0"]
device = "3179-2"
port = 2328

[lan]
type = "2617-001"
tap = "as400tap1"
mac = "02:00:00:00:26:18"
```

V3R1 `~/solstice-vms/demo-v3r1-sna/chassis.toml`:

```toml
[station."0.0"]
device = "3179-2"
port = 2334

[lan]
type = "2617-001"
tap = "as400tap0"
mac = "02:00:00:00:26:17"
```

These are **excerpts**: retain the existing `[machine]`, `[iop]`, `[listen]`, `[disk_unit.1]`, and `[tape]` sections. Our guests listened on `127.0.0.1` for their local 5250 consoles. The `cisc-v3r2-tape` machine image name is used even though the guest disks contain earlier OS/400 releases.

## 3. Linux bridge and TAP configuration

The Ubuntu host already had a NetworkManager-managed bridge `br-as400` and a persistent TAP device `as400tap0` attached to it. We needed to create only `as400tap1`. First inspect what exists:

```bash
ip tuntap show
nmcli -f NAME,TYPE,DEVICE connection show
nmcli device status
ip -br link
bridge link show
```

Observed before adding TAP1:

```text
as400tap0: tap persist user 1000
5: as400tap0: <NO-CARRIER,BROADCAST,MULTICAST,UP> ... master br-as400 state disabled
```

The commands actually used to add V2R3's TAP interface were:

```bash
# Execute only if as400tap1 does not already exist.
sudo ip tuntap add dev as400tap1 mode tap user "$(id -u)"
sudo ip link set dev as400tap1 master br-as400
sudo ip link set dev as400tap1 up

ip tuntap show
bridge link show
ip -br link show
```

For a different host, first create/configure `br-as400`, and create **both** TAP interfaces owned by the account running Solstice; attach both to the same bridge. An `ip`-created bridge can be initialized as follows if no bridge exists, but **these two commands were not needed in our recorded run**:

```bash
sudo ip link add name br-as400 type bridge
sudo ip link set dev br-as400 up
```

Likewise, if `as400tap0` is absent, create and attach it with the same three commands used for TAP1, substituting `as400tap0`.

**Important:** `ip tuntap ...` creates persistent TAP *devices* (they survive the VM process exiting), but this by itself does **not** configure restoration after a Linux **reboot**. We have **not** completed a reboot-persistence test for TAP1. Keep the bridge isolated from the household LAN unless you intentionally need outside L2 access.

After both VMs were IPL'd the host showed:

```text
$ bridge link show
5: as400tap0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 master br-as400 state forwarding priority 32 cost 2
6: as400tap1: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 master br-as400 state forwarding priority 32 cost 2
```

Both TAPs showing `NO-CARRIER` / `state disabled` **before** their guests open them is expected. `LOWER_UP` / `forwarding` after boot confirms the host L2 plumbing is live but does **not** alone prove SNA connectivity.

## 4. OS/400 V2R3 configuration (`S1000001`, no TCP/IP)

All commands in this section are entered on the **V2R3 console**, port **2328**.

### 4.1 Confirm Ethernet hardware and APPN identity

```cl
DSPHDWRSC TYPE(*CMN)
DSPNETA
```

The displayed resources included:

```text
CMB01                  9146   Combined function IOP
CMB02                  2617   Combined function IOP
  LIN01                2617   Comm Adapter
    LIN011  QESLINE     2617   Comm Port
    LIN011  QTILINE     2617   Comm Port
```

`DSPNETA` reported network `APPN`, local control point `S1000001`, default location `S1000001`, and node type `*ENDNODE`. `QESLINE` and `QTILINE` existed but were **VARIED OFF**; we created a separate SNA Ethernet line rather than changing those service lines.

### 4.2 Create and vary on the SNA Ethernet line

The following is the reproducible `CRTLINETH` form for the recorded settings. If a value is unavailable on this release, press **F4** and select the corresponding option in the command prompt.

```cl
CRTLINETH LIND(ETHSNA23) RSRCNAME(LIN011) ETHSTD(*ALL) AUTOCRTCTL(*YES)
DSPLIND LIND(ETHSNA23)
VRYCFG CFGOBJ(ETHSNA23) CFGTYPE(*LIN) STATUS(*ON)
WRKCFGSTS CFGTYPE(*LIN)
```

Recorded `DSPLIND` fields:

```text
Line description . . . . . : ETHSNA23
Category of line  . . . . . : *ELAN
Resource name . . . . . . : LIN011
Local adapter address  . . : *ADPT
Exchange identifier . . . : 05600001
Ethernet standard . . . . : *ALL
SSAP 04 / Maximum frame 1496 / Type *SNA
SSAP 06 and AA / Maximum frame 1496 / Type *NONSNA
Link speed . . . . . . . . : 10M
Autocreate controller . . : *YES
```

The line status screen then showed:

```text
Work with Configuration Status            System: S1000001
Description       Status
ETHSNA23          VARIED ON
QESLINE           VARIED OFF
QTILINE           VARIED OFF
```

No TCP/IP configuration or `STRTCP` is needed for this machine. `AUTOCRTCTL(*YES)` allows the V2R3 side to accept the controller initiated by V3R1.

## 5. OS/400 V3R1 configuration (`S1000002`)

All commands in this section are entered on the **V3R1 console** (originally configured on port **2334**; a later session used **2332**). This VM was re-cloned from `demo-v3r1-lan-baseline` after we discovered that the initial clone lacked `ETH2617`.

### 5.1 Confirm the existing line and network attributes

```cl
DSPNETA
DSPLIND LIND(ETH2617)
WRKCFGSTS CFGTYPE(*LIN)
```

Observed on the correct V3R1 clone:

```text
Line description . . . . . : ETH2617
Category of line  . . . . . : *ELAN
Resource name . . . . . . : LIN011
Network controller . . . . : ETH26NET
Local adapter address  . . : 020000002617
Exchange identifier . . . : 05600002
Ethernet standard . . . . : *ALL
SSAP 04 / Maximum frame 1496 / Type *SNA
SSAP 12 and AA / Type *NONSNA; SSAP C8 / Type *HPR
```

The line was **VARIED ON**, while the existing `ETH26NET` and `ETH26TCP` controller/device were **VARIED OFF**. This is fine: the existing line can carry SNA without starting the TCP/IP feature. Our `DSPNETA` values were `APPN` network, `S1000002` local control point/location, initially `*ENDNODE`.

We selected V3R1 as the APPN network node (V2R3 remained an end node):

```cl
CHGNETA NODETYPE(*NETNODE)
DSPNETA
```

The second `DSPNETA` confirmed `APPN node type: *NETNODE`.

### 5.2 Define the controller pointing to V2R3

The remote identifiers here come **from V2R3**, not V3R1:

- Remote network ID: `APPN`
- Remote CP: `S1000001`
- Remote exchange ID: `05600001`
- Remote adapter MAC: `020000002618` (no colons)
- V3R1's **local** Ethernet line: `ETH2617`

We created the APPC controller on V3R1 and then corrected its maximum frame size. In our first `DSPCTLD`, the controller had a default `MAXFRAME 16393`; we changed it to **1496** to match the line's SNA SSAP frames.

```cl
CRTCTLAPPC CTLD(SNA23CTL) LINKTYPE(*LAN) APPN(*YES) SWTLINLST(ETH2617) RMTNETID(APPN) RMTCPNAME(S1000001) ADPTADR(020000002618) EXCHID(05600001)
CHGCTLAPPC CTLD(SNA23CTL) MAXFRAME(1496)
DSPCTLD CTLD(SNA23CTL)
VRYCFG CFGOBJ(SNA23CTL) CFGTYPE(*CTL) STATUS(*ON)
WRKCFGSTS CFGTYPE(*CTL) CFGD(SNA23CTL)
```

> **Release note:** Use F4 prompting when entering `CRTCTLAPPC`, `CHGCTLAPPC`, or `WRKCFGSTS` if a release has different optional parameters. The controller and line values below are from the actual displayed V3R1 descriptions.

The corrected controller description showed:

```text
Controller description . . : SNA23CTL
Category of controller . . : *APPC
Link type . . . . . . . . : *LAN
Maximum frame size . . . : 1496
Remote network identifier : APPN
Remote control point . . . : S1000001
Exchange identifier . . . : 05600001
LAN remote adapter address: 020000002618
LAN DSAP . . . . . . . . . : 04
LAN SSAP . . . . . . . . . : 04
Autocreate device . . . . : *ALL
```

### 5.3 Confirm the successful SNA controller and device

Our V3R1 screen at **04:58:55** on 2026-11-14 recorded:

```text
Work with Configuration Status            System: S1000002
Description       Status
...
SNA23CTL          ACTIVE
  S1000001        ACTIVE
```

**This was our first OS/400-level success indicator.** The child device named after the V2R3 control point is active. Earlier, an untargeted `WRKCFGSTS CFGTYPE(*CTL)` display initially showed only other `Q*` controllers because the output spanned screens; it did not mean `SNA23CTL` was missing. Position to the name or use the targeted command above.

On V2R3, `ETHSNA23` was confirmed **VARIED ON**. We **did not yet record** the V2R3 automatically created controller's specific name/status; that remains a follow-up check.

## 6. Capture and inspect the real Ethernet SNA exchange

The entire L2 experiment runs on the host bridge, so capture on **`br-as400`**. We started the capture and then varied on the V3R1 APPC controller:

```bash
sudo tcpdump -i br-as400 -e -nn -s 0 -w /tmp/solstice-sna-first-attempt.pcap
# In the V3R1 5250 session, vary on SNA23CTL.
# Return to the Linux terminal and press Ctrl-C to stop tcpdump.

ls -lh /tmp/solstice-sna-first-attempt.pcap
sudo tcpdump -r /tmp/solstice-sna-first-attempt.pcap -nn -e -vv -c 30
```

Recorded capture summary:

```text
61 packets captured
61 packets received by filter
0 packets dropped by kernel
-rw-r--r-- 1 tcpdump tcpdump 5.6K Nov 14 05:01 /tmp/solstice-sna-first-attempt.pcap
```

### 6.1 Frame-level timeline (from the actual capture)

| Approx. time | Source → destination | Observed frame | Interpretation |
| --- | --- | --- | --- |
| `04:59:00.434` | `…26:17` → `…26:18` | LLC SAP `04/04`, XID command (`0xbf`, Poll) | V3R1 initiates SNA identity exchange. |
| `04:59:00.493` | `…26:18` → `…26:17` | XID response (Final) | V2R3 adapter replies. |
| `04:59:00.494–.610` | Both ways | Longer XID command/response frames | APPN/LLC capability and exchange-ID negotiation; `05600001` and `05600002` are visible in XID contents. |
| `04:59:00.654` | `…26:17` → `…26:18` | **SABME** (`0x7f`, Poll) | Request to establish LLC Type 2 connection. |
| `04:59:00.670` | `…26:18` → `…26:17` | **UA** (`0x73`, Final) | Connection establishment accepted. |
| `04:59:01.168` onward | Both ways | Numbered **I (Information)** frames | Bidirectional SNA data transfer starts. |
| `04:59:01.169` onward | Both ways | **RR (Receiver Ready)** frames | Peers acknowledge sequence numbers and are accepting data. |

Representative output (abridged, preserving actual times, MACs, and control fields):

```text
04:59:00.434317 02:00:00:00:26:17 > 02:00:00:00:26:18, 802.3, length 3:
    LLC dsap SNA (0x04), ssap SNA (0x04) Command, ctrl 0xbf: xid, Poll
04:59:00.493488 02:00:00:00:26:18 > 02:00:00:00:26:17, 802.3, length 3:
    LLC dsap SNA (0x04), ssap SNA (0x04) Response, ctrl 0xbf: xid, Final
04:59:00.653703 02:00:00:00:26:17 > 02:00:00:00:26:18, 802.3, length 3:
    LLC dsap SNA (0x04), ssap SNA (0x04) Command, ctrl 0x7f: sabme, Poll
04:59:00.669699 02:00:00:00:26:18 > 02:00:00:00:26:17, 802.3, length 3:
    LLC dsap SNA (0x04), ssap SNA (0x04) Response, ctrl 0x73: ua, Final
04:59:01.167751 02:00:00:00:26:18 > 02:00:00:00:26:17, 802.3, length 140:
    LLC dsap SNA (0x04), ssap SNA (0x04) Information, send seq 0, rcv seq 0
04:59:01.168772 02:00:00:00:26:17 > 02:00:00:00:26:18, 802.3, length 4:
    LLC dsap SNA (0x04), ssap SNA (0x04) Receiver Ready, rcv seq 1
```

These are **802.3 length-coded Ethernet frames with 802.2 SNA SAP 0x04**, not IPv4/ARP/TCP. The capture proves much more than an `UP` TAP: **XID exchange, LLC2 connection setup, two-way numbered information frames, and acknowledgments** over the emulated 2617s. Subsequent application tests (below) independently proved interactive passthrough and DDM file transfer.

To inspect more later, use:

```bash
sudo tcpdump -r /tmp/solstice-sna-first-attempt.pcap -nn -e -vv
# In Wireshark: open the same file and inspect the IEEE 802.2 LLC frames.
```

**Capture location:** `/tmp/solstice-sna-first-attempt.pcap` is on **`Linux lab host`**, not in this repository. `/tmp` is not durable: copy it to a permanent location before cleanup/reboot. We intentionally have **not** committed a binary PCAP or VM disks to the launcher repository.

## 7. Prove interactive APPC/5250 passthrough

On **V2R3 (`S1000001`)**, we initiated passthrough to **V3R1 (`S1000002`)**:

```cl
STRPASTHR RMTLOCNAME(S1000002)
```

The first attempt announced passthrough but failed with `APPC failure X'E01508640002320F'`. At the same time, V3R1 logged `CPI5906` (SNA negative response; sense `08640002`) and `CPF9E17` (licensed product `5763SS1`, license term `V3`, feature `5050`, usage limit exceeded). `WRKLICINF` on V3R1 showed **usage limit 0**. For this isolated test system, the operator changed the displayed usage limits to `*NOMAX` after reviewing the license information, then retried. **Passthrough succeeded and displayed the remote V3R1 Sign On screen.**


*Observed on the V2R3-side terminal: the remote Sign On panel identifies system `S1000002`, subsystem `QINTER`, display `QPADEV0001`.*

The earlier SNA negative response and license error were contemporaneous; the successful retry after correcting the test system's license usage limits strongly supports a license-related blocker for that attempt. Do **not** set production license limits beyond your actual entitlements. A separate V3R1 `CPI93B8` LIC problem (`#NMMDS`, `SRCB600FDC5`, problem `2631817097`) was also logged; we did not establish a causal relationship between that log entry and the passthrough failure.

For session checks, use `WRKCFGSTS CFGTYPE(*CTL)` / `WRKCFGSTS CFGTYPE(*DEV)` and option **9=Display mode status** on the active APPC device. Both sides reported `BLANK` mode **Started**, with negotiated session limits **8 total, 4 local, 4 remote**; `SNASVCMG` and `CPSVCMG` were also Started. No `APING` or TCP/IP command is required.

## 8. Transfer the V2R3 COBOL source member to V3R1 using DDM

**Verified outcome:** Source **`QGPL/QCBLSRC(VERIFY)` on V2R3** was copied over SNA to **`QGPL/QCBLSRC(DDMTEST)` on V3R1**. The operator then opened `DDMTEST` directly in a separate V3R1 console; its contents matched the `VERIFY` source beginning with `PROCESS OPTIONS.`, `IDENTIFICATION DIVISION.`, `PROGRAM-ID. VERIFY.`, and `INSTALLATION. TORONTO LABORATORY.`

### 8.1 Confirm the source and remote destination

On **V2R3**:

```cl
DSPPFM FILE(QGPL/QCBLSRC) MBR(VERIFY)
```

This is a **source physical file member**, not the temporary compiled program `QTEMP/VERIFY` created during an earlier compiler test. The source is a COBOL sample with line sequence/date fields and a `PROGRAM-ID. VERIFY.` header.

On **V3R1**, verify that `QGPL/QCBLSRC` is a physical source file and that `DDMTEST` does **not** already exist if using `MBROPT(*ADD)`:

```cl
DSPOBJD OBJ(QGPL/QCBLSRC) OBJTYPE(*FILE)
DSPFD FILE(QGPL/QCBLSRC)
```

If the receiving source file is absent, it must be created/configured first with an appropriate source record length (in this lab, the temporary separate test source file was created with `CRTSRCPF ... RCDLEN(92)`). Avoid recreating or overwriting an existing `QCBLSRC` file. A newly created `CRTSRCPF` file has **no member until one is added**, for example by `ADDPFM` or an appropriate copy operation.

### 8.2 Create the DDM file on V2R3

Enter on **V2R3 (`S1000001`)**, pointing `RMTLOCNAME` at **V3R1 (`S1000002`)**:

```cl
CRTDDMF FILE(QGPL/CBL23DDM) RMTFILE(QGPL/QCBLSRC) RMTLOCNAME(S1000002) RMTNETID(APPN) MODE(BLANK)
```

Verify the created DDM description:

```cl
DSPOBJD OBJ(QGPL/CBL23DDM) OBJTYPE(*FILE)
DSPDDMF FILE(QGPL/CBL23DDM)
```

Check that the local object is `*FILE`, attribute `DDMF`, and that its remote file is **`QGPL/QCBLSRC`**, remote location **`S1000002`**, network **`APPN`**, mode **`BLANK`**. The earlier `DSPDDMF` observation was from a preliminary `SNACBLDDM` test, illustrating those fields; the **successful final transfer used `CBL23DDM`**, not `SNACBLDDM`.


### 8.3 Copy the member across SNA

On **V2R3**, the following is the **actual successful command**, as shown by the operator (case and line wrapping normalized):

```cl
CPYF FROMFILE(QGPL/QCBLSRC) TOFILE(QGPL/CBL23DDM) FROMMBR(VERIFY) TOMBR(DDMTEST) MBROPT(*ADD) CRTFILE(*YES)
```

Observed completion message:

```text
Member DDMTEST added to file CBL23DDM in QGPL.
```

**Why this is remote:** `CBL23DDM` is the **local DDM proxy object** whose `RMTFILE` is `QGPL/QCBLSRC` on `S1000002`. In contrast, our earlier command with **both** `FROMFILE(QGPL/QCBLSRC)` and `TOFILE(QGPL/QCBLSRC)` merely created `DDMTEST` **on the same V2R3 system**; that successful local copy was *not* an SNA transfer.

`MBROPT(*ADD)` was appropriate because `DDMTEST` was a new destination member. Do not repeat an `*ADD` copy to an existing member; inspect the destination and choose the intended behavior first. `CRTFILE(*YES)` appeared in the successful command, but it does not replace the need to identify the correct remote file and member.

### 8.4 Independently verify on V3R1

Switch to the **V3R1 console** (the successful verification used console port **2332**), outside the V2R3 command session:

```cl
DSPPFM FILE(QGPL/QCBLSRC) MBR(DDMTEST)
```


*The receiving console independently showed the copied source records in its own local member; it was not reading through the sender's DDM object.*

### 8.5 Packet capture during DDM troubleshooting

We also recorded a **separate, earlier DDM diagnostic capture** on the Linux host:

```bash
sudo tcpdump -i br-as400 -e -nn -s 0 -w /tmp/solstice-sna-ddm-verify.pcap
# Reproduce a DDM operation on the V2R3 console, then Ctrl-C.
ls -lh /tmp/solstice-sna-ddm-verify.pcap
sudo tcpdump -r /tmp/solstice-sna-ddm-verify.pcap -nn -e -tttt | tail -n 40
```

The actual capture summary was **184 packets, 0 dropped, 24K**, with bidirectional `802.3` SNA LLC `0x04` numbered I-frames and RR acknowledgments (for example around `2026-11-14 05:57:23`). This proves DDM troubleshooting occurred while the LLC2/SNA link exchanged data. **Do not describe that earlier capture as a capture of the final successful `CBL23DDM` copy**; that correlation was not recorded. To capture a repeat of the successful copy, start a new PCAP immediately before the operation, give the destination a **new** member name, and check it on V3R1 afterward.

### 8.6 Mistakes and diagnostics encountered along the way

- The initial DDM proxy was `QGPL/SNACBLDDM`, aimed at remote `QGPL/SNACBL`; the final successful transfer instead used `QGPL/CBL23DDM` aimed at V3R1 `QGPL/QCBLSRC`.
- `TOMBR(*FIRST)` was rejected for the DDM target. Supply an explicit member name, such as `DDMTEST`.
- `CPD3232` ("No authority to objects needed for file SNACBLDDM") identified insufficient authority related to remote `QGPL/SNACBL` when adding member `SNACBL`. Earlier target-file/member setup and access checks therefore failed. The direct DDM `DSPPFM` later reached an *empty* `SNACBL` member, but this was **not** the completed transfer.
- `*PUBLIC` authority to the preliminary target was displayed as `*CHANGE`, owner `QSECOFR` had `*ALL`. A blanket authority change is **not a prerequisite established by the final success** and should not be added to a production recipe.
- Always verify a DDM success from the *receiving* VM's local file/member. The success message on the sending system alone is not the final proof.

## 9. Problems encountered and lessons

### Wrong V3R1 clone

Our first `demo-v3r1-sna` was cloned from a directory named `demo-v3r1-unconfigured`. The guest came up as the expected system `S1000002`, and the 2617 appeared in its TOML, but the **OS/400 `ETH2617` line description did not exist**. We stopped and replaced the test clone with one sourced from the **verified `demo-v3r1-lan-baseline`**; then the `DSPLIND` and controller configuration succeeded.


*The observed line-description error shows that a `[lan]` in `chassis.toml` does not create OS/400 configuration objects on a guest disk.*

### Other checks worth keeping

- **TAP `NO-CARRIER` while the VM is off:** expected. Recheck when the emulator is running; `forwarding` proves link attachment, not SNA protocol health.
- **Existing TCP/IP controller remains varied off on V3R1:** okay. `ETH2617` is the line to vary on; Ethernet SNA uses SAP 04 independent of `ETH26TCP`.
- **Controller default maximum frame 16393:** our first `SNA23CTL` description had this value. We changed it to **1496** and verified it in `DSPCTLD` before varying on.
- **Only Q* controllers visible in `WRKCFGSTS`:** move down/position to `SNA23CTL` or target that configuration description directly. An untargeted status page is not complete inventory.
- **Remote identifiers reversed:** `RMTCPNAME`, `EXCHID`, and `ADPTADR` on V3R1 must identify **V2R3** (`S1000001`, `05600001`, `020000002618`).
- **Do not confuse host TN5250 with SNA between guests:** console sockets (2328 and initially 2334; a later V3R1 session used 2332) are independent of the guest Ethernet/SNA link.
- **Older OS/400 releases:** the reference guide specifically notes that `WRKAPPNSTS` and `APING` are **not available on V3 and earlier**. Do not use them as required checks for this V2R3/V3R1 experiment; use `WRKCFGSTS`, `DSPMSG QSYSOPR`, and a real passthrough attempt.

## 10. Remaining follow-up checks

1. On **V2R3**, inspect the APPC controller/device autocreated after V3R1 initiated the session. Record its description, varied-on/active status, and any `QSYSOPR` messages.
2. Optionally recapture **one new, named DDM member transfer** from start to finish, correlating timestamps with the resulting file contents; preserve the PCAP alongside the other captures.
3. Preserve both `/tmp/solstice-sna-first-attempt.pcap` and `/tmp/solstice-sna-ddm-verify.pcap` somewhere durable; optionally add small selected capture artifacts to `docs/captures/` later.
4. Make the TAP/bridge setup reboot-persistent if this is to become a repeatable host lab, and validate after reboot.

## References

- [Try-AS/400 — Networking two AS/400 over LAN with SNA](https://try-as400.pocnet.net/wiki/Networking_two_AS/400_over_LAN_with_SNA) (line/controller/APPN approach; contains important V3 command caveats).
- [Solstice VM Launcher README](../README.md) (VM lifecycle, safe cloning, and console launching).

*Recorded from the operator's terminal output, OS/400 5250 screens, and `tcpdump` session on 2026-11-14. Values above refer specifically to the two clones and host in this lab.*
