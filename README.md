# x96-revival

**Recovering a hard-bricked Amlogic S905W TV box (X96 mini) over USB - from a
bootloop with no UART to a verified flash and a booting Android.**

This repo captures the whole operation: the reverse-engineered USB protocol, the
tooling, the procedure, and - most importantly - every trap that cost time
along the way.

---

## The story

An X96 mini (Amlogic S905W) was bricked: bootloop, no serial console, no reset
button reachable. The only entry point left was the SoC's **USB "WorldCup"**
gadget (`1b8e:c003`), which exposes three firmware stages over USB: BootROM
(`IDENTIFY 0-7-0-16`), SPL/BL2 from eMMC (`2-4-0-0`), and a full u-boot
(`v2_burning`).

Recovery, compressed:

1. **Reverse-engineered the protocol** from the official
   `USB_Burning_Tool v2.2.4` DLLs and from the open-source
   `yangfl/amlogic-update`, cross-checked against Amlogic u-boot sources and a
   TX3-mini firmware image. Result: `docs/PROTOCOL.md`.
2. **Wrote standalone Linux tools** (pyusb) for identifying, RAM-booting and
   flashing the box. On the SPL this validated the write path, but the SPL
   firmware (`aml_tiny_usbtool`) has no media channel, so a persistent flash
   from Linux alone was not possible.
3. **Fixed the official tool's crash**: it shipped with `mfc100.dll` ==
   `mfc100u.dll` (ANSI MFC replaced by Unicode MFC) -> access violation right
   after launch. Swap in the genuine ANSI MFC100 and it runs.
4. **Configured a Windows VM** on the Proxmox host with the USB controller
   passed through as **PCI** (QEMU `usb-host` leaves
   `CurrentConfigurationValue == 0`, which the tool rejects).
5. **Power-cycled the box into ROM mode** and flashed the TX3-mini Android
   image. The tool reported `100%` / `Success: 1, Error: 0`, with **SHA1
   verification** of the written partitions. One final power-cycle and Android
   booted.

## The result

- Box recovered and booting Android.
- A clean, reproducible procedure (`docs/FLASH_PROCEDURE.md`).
- A hardened multi-purpose tool (`tools/x96flash.py`).
- All the pitfalls documented (`docs/GOTCHAS.md`, `docs/TROUBLESHOOTING.md`).

---

## Repository layout

```
x96-revival/
├── README.md                      this file
├── LICENSE                        MIT
├── docs/
│   ├── PROTOCOL.md                the WorldCup USB protocol, consolidated
│   ├── FLASH_PROCEDURE.md         step-by-step for any S905W/S905X box
│   ├── GOTCHAS.md                 every trap (mfc100, config 0, wedge, ...)
│   ├── TROUBLESHOOTING.md         symptom -> cause -> fix
│   └── logs/                      sanitized evidence logs from the night
├── tools/
│   ├── x96flash.py                hardened romboot/flasher (argparse, dry-run)
│   └── powercycle.sh              uhubctl + sysfs fallback
├── patches/
│   └── yangfl-identify-first.patch  identify-first fix for amlogic-update
└── firmware-notes/
    ├── README.md                  TX3-mini image layout
    ├── commands.txt               verbatim image entry order
    ├── platform.conf              S905W memory map
    └── partitions.md              eMMC partition table from the DTB
```

Directories `docs/logs/`, `firmware-notes/` and `patches/` are supporting
material; the two files you actually run are in `tools/`.

---

## Quick start

### Route A - official Burning Tool (this is what worked)

Read `docs/FLASH_PROCEDURE.md` §2. Short version:

1. Replace `mfc100.dll` with the genuine **ANSI** MFC100.
2. Pass the USB controller through to the Windows VM as **PCI**.
3. Preload the image into the guest cache.
4. Start the flash and **power-cycle the box into ROM mode** immediately.

### Route B - Linux

```bash
# identify the stage (ROM or SPL)
python3 tools/x96flash.py identify

# simulate the flash (works even without pyusb / without a device)
python3 tools/x96flash.py --dry-run flash --fw-dir /path/to/fw/unpacked

# load DDR + u-boot into RAM from the SPL, then flash
python3 tools/x96flash.py romboot --fw-dir /path/to/fw/unpacked
python3 tools/x96flash.py flash   --fw-dir /path/to/fw/unpacked

# wait for the box, romboot, flash - in one loop
python3 tools/x96flash.py chase 240 --fw-dir /path/to/fw/unpacked \
        --fip /path/to/u-boot.bin.fip

# power-cycle a bus-powered box
tools/powercycle.sh 5
```

`tools/x96flash.py --help` lists the subcommands:
`identify`, `bl2-boot`, `romboot`, `flash`, `chase`, `powercycle`, `tplcmd`,
`bulkcmd`, `mread`, `mwrite`.

Requirements: Python 3.8+, `pyusb` + a libusb backend (for the device
commands), optionally `uhubctl`.

### The three fixes, if you read nothing else

1. `mfc100.dll` must be **ANSI**, never a renamed `mfc100u.dll`.
2. The USB controller must be **PCI-passthrough** to the VM, not `usb-host`
   (`CurrentConfigurationValue == 0` otherwise).
3. The box must be **physically power-cycled into ROM mode** right before the
   flash; and after a successful flash, another power-cycle makes Android boot.

---

## What is *not* in this repo

- Vendor firmware images, DLLs and the installer (copyright). Supply your own.
- Real IPs, hostnames, credentials: everything is sanitized to placeholders
  such as `<PVE-IP>`, `<pve-host>`, `<workstation>`.

## Status

The Linux tools were validated on real hardware up to the RAM-load stage; the
persistent flash was completed with the official tool from the BootROM stage
(see `docs/FLASH_PROCEDURE.md` and `docs/logs/`). `tools/x96flash.py` is
written to be safe by default (`--dry-run`, explicit dangerous subcommands).

## License

MIT - see `LICENSE`. This is a reverse-engineering / interoperability project;
use it only on hardware you own.
