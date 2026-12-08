# Flash procedure - any Amlogic S905W / S905X "WorldCup" box

This is the procedure that actually recovered the bricked X96 mini. It should
apply to any Amlogic box that exposes the `1b8e:c003` USB gadget (X96 mini,
TX3 mini, and most GXL/GXM TV boxes).

There are two routes:

- **Route A - official `USB_Burning_Tool v2.2.4` inside a Windows VM** with PCI
  passthrough of the USB controller. *This is the one that produced a verified
  flash.*
- **Route B - Linux `tools/x96flash.py`.** Great for diagnosis and RAM loads;
  on this box the SPL has no media channel, so a persistent flash could not be
  completed from Linux alone.

Both rely on the same three hard-won fixes (§1). Read `GOTCHAS.md` first.

---

## 0. Prerequisites

| Item | Value |
|------|-------|
| Box USB identity | `1b8e:c003`, `bcdDevice 0x20`, `GX-CHIP` |
| Firmware | TX3-mini S905W full image (`.img`, ~1.4 GB) |
| Windows VM | 2 vCPU / 4 GB / ~20 GB disk, driver `libusb0.sys` (libusb-win32) |
| Proxmox host | IOMMU enabled (`intel_iommu=on` / `amd_iommu=on`) |
| Tools | `innoextract`, `uhubctl`, `libusb`, `dtc` |

The vendor firmware image is **not** distributed in this repo (copyright).
Supply your own for the exact board.

---

## 1. The three fixes (why naive attempts fail)

1. **`mfc100.dll` must be the ANSI MFC100, not a renamed `mfc100u.dll`.**
   A common broken setup has `mfc100.dll == mfc100u.dll` (Unicode). The tool
   then crashes right after launch (`0xC0000005`, write at `0x1`, inside
   `mfc100.dll`). Replace it with the genuine ANSI `mfc100.dll`
   (v10.0.40219.473, 4400784 B). See `GOTCHAS.md` §1.
2. **The USB controller must be passed through as PCI**, not as a `usb-host`
   device. With `usb-host`, `CurrentConfigurationValue` reads 0 and the tool's
   scanner (`AmlUsbScanX3.dll`) refuses the device with
   `Error burning device configuration value`. PCI passthrough fixes it.
   See `GOTCHAS.md` §2.
3. **The box must be power-cycled into BIOS/ROM mode `0-7-0-16` right before
   the flash.** The first attempt at `2-4-0-0`/romcode fails with
   `0x10302001`. Unplug the 5 V jack ~30 s, replug, start the flash. On some
   revisions hold the reset/toothpick during power-up so the BootROM window is
   reached. See `GOTCHAS.md` §5.

---

## 2. Route A - official Burning Tool in a Windows VM

### 2.1 Prepare the tool

1. Recover the official tools from the installer (no packer, no encryption):

   ```bash
   innoextract -e -d out Amlogic_USB_Burning_Tool_v2.2.4.exe
   ```

2. Install/copy the app, then **replace `mfc100.dll`** inside
   `%LOCALAPPDATA%\Amlogic\USB_Burning_Tool\` with the genuine ANSI MFC100
   (keep `mfc100.dll.goodbak`). Do **not** restore a `mfc100u.dll` copy.
3. Install the `WorldCup Device` driver (libusb-win32 / `libusb0.sys`), bound to
   `USB\VID_1B8E&PID_C003`.

### 2.2 Pass the USB controller through

On the Proxmox host (`<pve-host>`, `<PVE-IP>`):

```bash
lspci -nnk | grep -A3 -i usb            # find the controller with the box
# e.g. 0000:00:1a.0 EHCI, IOMMU group isolated
qm set <VMID> --hostpci0 0000:00:1a.0,pcie=1
qm stop <VMID> && qm start <VMID>
```

Once inside the guest, the box must appear as `GX-CHIP` with **Status OK** and
`CurrentConfigurationValue != 0`. Do **not** use `--usb0 host=1b8e:c003` for the
flash itself; keep it only for emergency diagnosis.

### 2.3 Preload the image into the guest cache

The guest disk is often slow (thin LVM on an HDD). Fully read the image once
right before launching the tool so "Image Checking" does not stall:

```powershell
[IO.File]::OpenRead('C:\fw.img') | % { $b = New-Object byte[] 1048576
  while ($_.Read($b,0,$b.Length) -gt 0) {} }
```

### 2.4 The actual flash

1. On the host, make sure the vfio driver holds the controller and the box is
   powered. If the box is still in burn mode, unplug the 5 V jack ~30 s.
2. Start the tool (interactive session) with the image, e.g.:
   `USB_Burning_Tool.exe C:\fw.img`.
3. **Immediately power-cycle the box** (and hold the reset/toothpick if your
   revision needs it) so it enumerates in ROM mode.
4. Click **Start**. Expected good run:

   ```
   check img crc success!
   Download meson1.dtb          <- box is in ROM mode 0-7-0-16
   -------------ERASE FLASH-----------
   ... partitions ...
   verify sha1sum ...           <- SHA1 verification
   save_setting
   burn_complete 3 -> [0x00000000]   (SUCCESS)
   ```

5. Success line: `100%: <flashed>` / `Success: 1, Error: 0`.

### 2.5 Make Android boot

If "Reset after success" was unchecked, the box stays in burn mode. **Unplug the
5 V jack ~30 s then replug**: the freshly flashed eMMC now boots Android.

### 2.6 Clean up

```bash
qm stop <VMID>
qm set <VMID> --delete hostpci0
# rebind the controller from vfio-pci back to its native driver (e.g. ehci-pci)
```

---

## 3. Route B - Linux `tools/x96flash.py`

Useful for diagnosis, for RAM loads, and on boxes whose u-boot really runs
`v2_burning` (media channel available).

```bash
# 1. Identify (ROM 0-7-0-16 or SPL 2-4-0-0)
python3 tools/x96flash.py identify

# 2. From the BootROM window, run the AMLC handshake with the FIP blob
python3 tools/x96flash.py bl2-boot --fip /path/to/u-boot.bin.fip

# 3. Or load DDR+u-boot into RAM from the SPL
python3 tools/x96flash.py romboot --fw-dir /path/to/fw/unpacked

# 4. Once a full u-boot is up, flash the partitions
python3 tools/x96flash.py flash --fw-dir /path/to/fw/unpacked

# 5. Or do everything in a loop, waiting for the box
python3 tools/x96flash.py chase 240 --fw-dir /path/to/fw/unpacked \
        --fip /path/to/u-boot.bin.fip

# Simulate without touching the device
python3 tools/x96flash.py --dry-run flash
```

On this particular box the SPL has **no media channel**, so `flash` fails at
the SPL. The RAM loads (`romboot`) validated the write path, but the persistent
flash was done via Route A. See `PROTOCOL.md` §3 and §13.

---

## 4. Verification

- `IDENTIFY` changes to the u-boot/`v2_burning` version (not `2-4-0-0`).
- The tool log ends with `burn_complete ... -> [0x00000000]`.
- Partition SHA1s match the manifest (see `firmware-notes/partitions.md`).
- After a power-cycle (jack unplug), Android boots.

SHA1s observed during the successful flash:

```
system.PARTITION  sha1sum 6adbd9e5... (transfer complete)
bootloader        sha1sum f514ce53... (ItemSize 753664)
```

---

## 5. If something goes wrong

See `docs/TROUBLESHOOTING.md`. Quick rule of thumb:

- Box absent from `lsusb` / `descriptor read -110` -> **physical power-cycle**.
- `Error burning device configuration value` -> **PCI passthrough**, not
  `usb-host`.
- Tool crashes on launch -> **`mfc100.dll` is the Unicode copy**; put back the
  ANSI one.
- Stuck at `0x10302001` -> box not in ROM mode; power-cycle and retry
  immediately.
