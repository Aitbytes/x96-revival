# Troubleshooting - symptom -> cause -> fix

Everything below was actually observed while recovering the X96 mini. For the
full rationale see `GOTCHAS.md`; for the protocol see `PROTOCOL.md`.

---

## Quick table

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| `Fatal Error ... crash.dmp` before the tool window | `mfc100.dll` is the Unicode copy | Replace with the genuine ANSI MFC100 (§1) |
| Tool runs but the device list stays empty; `Error burning device configuration value` | `CurrentConfigurationValue == 0` with QEMU `usb-host` | Pass the USB controller through as PCI (§2) |
| `lsusb` empty or `descriptor read/64, error -110` in a loop | Gadget wedged at firmware level | Physical power-cycle (jack unplug ~30 s) (§3) |
| Box reappears on the bus after EHCI rebind but never enumerates | Hard-wedged gadget | Power-cycle; rebind is not enough (§3) |
| Flash stalls/errors at `0x10302001` (Romcode) | Box not in ROM mode `0-7-0-16` | Power-cycle (hold reset/toothpick) and retry immediately (§4) |
| `[Errno 16] Resource busy` on bulk OUT | Two pyusb handles open | Use a single handle (§5) |
| Device stalls after the first 512 B of a RAM write | Whole-file checksum used for `WR_LARGE_MEM` | Per-64 KiB-piece checksum (§6) |
| 2nd `WR_LARGE_MEM` fails whatever you try | One `0x11` per enumeration on the SPL | Power-cycle before re-writing (§6) |
| `TPL_CMD`/`BULK_CMD` time out | No `IDENTIFY` in the session | Send `IDENTIFY` first (§7) |
| `TPL_STAT` returns the command text | SPL `aml_tiny_usbtool` echoes; it is not `v2_burning` | Switch to the official tool / BootROM route (§7) |
| Media channel `USBError(5)` | SPL has no download channel | Use the official tool from BootROM (§8) |
| `uhubctl` off/on does nothing | Box powered by its DC jack | Unplug the jack ~30 s (§9) |
| "Image Checking" hangs forever in the guest | Slow thin LVM/HDD | Preload the image into cache (§10) |
| Box stays in burn mode after a successful flash | "Reset after success" unchecked | Pull the jack ~30 s, replug (§9) |
| Box stuck after a bad RAM load (`RUN` at a wrong address) | Arbitrary code execution / MMIO | Power-cycle; use link addresses from `platform.conf` (§11) |

---

## §1 Tool crashes on launch

```
Fatal Error - The program has encountered a fatal error and will close.
The dump file crash.dmp is at same directory with the program.
```

- Inspect `crash.dmp` (minidump): exception `0xC0000005`, write at `0x1`, in
  `mfc100.dll` offset `0x2559DA` => `mfc100.dll` is `mfc100u.dll` renamed.
- Replace with the genuine ANSI MFC100 (`10.0.40219.473`, 4400784 B, SHA256
  `F6EC27...B4DC`). Keep a `goodbak`.
- `crash.dmp` lands in the process CWD, so look in `C:\Windows\SysWOW64\` and
  `C:\Users\<win-user>\` too.

## §2 Device never listed

`AmlUsbScanX3.dll` requires `CurrentConfigurationValue != 0`. With QEMU
`usb-host` it stays 0. Fix by PCI passthrough of the controller:

```bash
qm set <VMID> --hostpci0 0000:00:1a.0,pcie=1
qm stop <VMID> && qm start <VMID>
```

Remove `--usb0 host=...` for the flash run. Confirm inside the guest that the
box shows config 1.

## §3 Box does not enumerate / wedged gadget

`dmesg`:

```
usb 1-1.2: new high-speed USB device number N using ehci-pci
usb 1-1.2: device descriptor read/64, error -110
usb 1-1.2: device not accepting address N, error -71
usb 1-1-port2: unable to enumerate USB device
```

Host-side rebinds (`ehci-pci`, hub) do not recover a hard wedge. Do a
**physical power-cycle** (unplug the 5 V jack ~30 s). The watcher
`docs/logs/watch_recover.log` shows an example of a passive recovery watcher
that stayed `absent`.

## §4 Flash fails at romcode `0x10302001`

The box entered burn mode but not in ROM mode. Power-cycle right before
clicking Start (and hold the reset/toothpick if needed) so `IDENTIFY` shows
`0-7-0-16`. The successful run logs `Download meson1.dtb` first - that proves
ROM mode.

## §5 `[Errno 16] Resource busy`

Two pyusb handles. Use `x96flash.py` (single-handle `open_device`), or:

```python
d.reset(); usb.util.dispose_resources(d); del d
time.sleep(1); d = usb.core.find(...); usb.util.claim_interface(d, 0)
```

## §6 RAM write stalls / second write fails

`WR_LARGE_MEM` needs a **per <= 64 KiB piece** checksum, and the SPL allows
only **one** `0x11` per enumeration. Both are implemented in
`tools/x96flash.py:write_large_mem`. To retry, power-cycle first.

## §7 `TPL_*` timeouts / echo status

Send `IDENTIFY_HOST (0x20)` in the same session before any `TPL_CMD` /
`TPL_STAT` / `BULK_CMD`. On the SPL `TPL_STAT` is an echo, not a status -
there is no media channel there. Use the BootROM + official tool route.

## §8 Media channel fails

`AM_REQ_DOWNLOAD (0x32)` returns `USBError(5)` at the SPL: the firmware is
`aml_tiny_usbtool`, which has no download path. Only a real `v2_burning`
u-boot exposes `0x32`/`0x33`. Switch to the official tool (Route A).

## §9 `uhubctl` does not reset the box

The box is powered by its own jack, not USB VBUS. `uhubctl -a off` toggles the
**port**, not the SoC. Unplug the jack ~30 s:

```bash
# bus-powered boxes only:
tools/powercycle.sh 5            # uhubctl, then sysfs fallback
```

## §10 "Image Checking" hangs

Pre-read `C:\fw.img` into the OS cache right before launching the tool. See
`FLASH_PROCEDURE.md` §2.3.

## §11 Box stuck after a bad RAM load

Running `u-boot.bin.fip` at an address other than its link address executes
arbitrary code. Stick to `platform.conf` addresses. Recovery = physical
power-cycle.

---

## Diagnostic commands

```bash
# Is the gadget present, and at which stage?
python3 tools/x96flash.py identify

# Kernel view (host)
dmesg | tail -40
lsusb -d 1b8e:c003 -v 2>/dev/null | head
lsusb -t                       # find the hub/port for uhubctl

# Simulate the flash without touching anything
python3 tools/x96flash.py --dry-run flash --fw-dir /path/to/fw/unpacked

# Look at the historical evidence logs
less docs/logs/x96flash.log
less docs/logs/fip_sram.log
less docs/logs/flashfull.log
```
