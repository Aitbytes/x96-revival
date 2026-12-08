# Gotchas - every trap found during the recovery

Hard-won lessons, in roughly the order they bite. Each one cost real time.

---

## 1. `mfc100.dll` must be ANSI, not a renamed `mfc100u.dll`

**Symptom.** `USB_Burning_Tool.exe` shows
`Fatal Error - The program has encountered a fatal error and will close. The
dump file crash.dmp is at same directory with the program.` before its window.

**Cause.** `mfc100.dll` in `%LOCALAPPDATA%\Amlogic\USB_Burning_Tool\` is a copy
of `mfc100u.dll` (Unicode MFC) renamed. The app imports the **ANSI** MFC100
symbols; the Unicode binary is ABI-incompatible. Crash dump:
`0xC0000005`, write at `0x1`, inside `mfc100.dll` offset `0x2559DA`,
`EIP 0x6F0459DA`.

**Fix.** Use the genuine ANSI `mfc100.dll`: filever `10.0.40219.473`,
`4400784` bytes, SHA256
`F6EC278F26882A7483A63DF9CAB5014C932B62B4BC40C2919CD3C39B004FB4DC`.
The bad copy is `4422992` bytes, SHA256 starting `BC5084...`.

Keep a `mfc100.dll.goodbak`. Never restore a `mfc100u.dll` copy as
`mfc100.dll`. Note: `crash.dmp` is written to the process **current directory**,
so dumps can appear in `C:\Windows\SysWOW64\` or `C:\Users\<win-user>\`.

---

## 2. `CurrentConfigurationValue == 0` -> use PCI passthrough, not `usb-host`

**Symptom.** The tool never lists the box and logs
`[PortN]Error burning device configuration value`.

**Cause.** `AmlUsbScanX3.dll` matches the literal string
`USB\VID_1B8E&PID_C003` and then checks byte at offset `0x16`
(`CurrentConfigurationValue` in `USB_NODE_CONNECTION_INFORMATION_EX`). If it is
0, the device is rejected. With QEMU `usb-host`, the value stayed 0 even after
`InitialConfigValue=1`, an EHCI controller added hot, and a clean high-speed
enumeration.

**Fix.** Pass the whole **USB controller** through as PCI
(`qm set <VMID> --hostpci0 <bdf>`), not `--usb0 host=1b8e:c003`. Inside the VM
the box then enumerates with config 1.

---

## 3. The installer is an ordinary Inno Setup payload

The `Amlogic_USB_Burning_Tool_v2.2.4.exe` "high entropy blob" is just an
**Inno Setup 5.5.0 (Unicode)** LZMA payload - no packer, no encryption:

```bash
innoextract -l Amlogic_USB_Burning_Tool_v2.2.4.exe
innoextract -e -d out Amlogic_USB_Burning_Tool_v2.2.4.exe
```

Don't waste time trying to "unpack"/decrypt it.

---

## 4. Any unsupported request at the SPL wedges the gadget

At `2-4-0-0`, requesting something the firmware does not implement makes the
device stop answering entirely; it then needs a re-enumeration, and often a
**power-cycle**:

| Request | SPL reaction |
|---------|--------------|
| `RD_LARGE_MEM 0x12` | timeout -> wedge |
| `READ_MEM 0x02` | timeout -> wedge |
| media `0x32` / `0x33` | timeout -> wedge |
| `PASSWORD 0x35` | timeout -> wedge |
| AMLC `0x50` | timeout |

Once wedged, `dmesg` shows `device descriptor read/64, error -110` and
`device not accepting address, error -71`; EHCI rebind can make the box
reappear on the bus but it will not enumerate.

`tools/x96flash.py` surfaces this as a `WedgeError` with the power-cycle
reminder.

---

## 5. `uhubctl` does NOT reset the SoC when the box has its own DC jack

`uhubctl -l <hub> -p <port> -a off/on` cuts the **USB port** VBUS. The box is
nonetheless powered by its own 5 V **jack**, so the SoC keeps running:

- it does reset when the box is genuinely **bus-powered** (USB only);
- it does **not** reset an X96 mini on its jack - proven by attempting 15 s,
  32 s and 120 s OFF, plus port/PCI resets and hub rebinds. The box stayed in
  whatever state it was in.

Hard-wedge rule: **unplug the 5 V jack ~30 s**. That is also what finally makes
Android boot after a successful flash (the "Reset after success" option was off).

The helper `tools/powercycle.sh` prefers `uhubctl`, then falls back to sysfs
(`<hub>-port<N>/disable` or `/authorized`).

---

## 6. The BootROM window is < 1 s, and the eMMC bootloader usually wins

The box boots straight into the SPL `2-4-0-0` (~0.33 s after power-on). The
BootROM `0-7-0-16` window is < 1 s at power-on and, on this revision, is only
reliably caught by **holding the reset/toothpick during power-up**. The AMLC
handshake is BootROM-only - calling it from the SPL just times out.

---

## 7. Two open pyusb handles -> EBUSY (the "Resource busy" ghost)

The original `romboot.py` opened two handles:

```python
d0 = AmlDevice(); d0.usb_reset(); time.sleep(0.5)
d  = AmlDevice()               # 2nd handle, d0 not closed
...
d.write_large_mem(...)         # -> [Errno 16] Resource busy
```

A 2nd `set_configuration(1)` is refused (interface 0 already claimed), the 2nd
handle's bulk endpoints never activate, and every write returns
`LIBUSB_ERROR_BUSY (16)`. `dmesg`: `usbfs: interface 0 claimed by usbfs while
'python3' sets config #1`.

**Fix.** One handle: `open -> reset -> close -> reopen -> claim_interface(0) ->
IDENTIFY`. Implemented in `x96flash.py:open_device`.

---

## 8. `WR_LARGE_MEM` checksum is per <= 64 KiB piece

Computing the 16-bit checksum over the whole file makes the device stall after
the first 512-byte packet and then wedge. The official tool splits into
`<= 0x10000` pieces and checksums **each piece**. See `PROTOCOL.md` §7.

---

## 9. `WR_LARGE_MEM` is one-shot per enumeration (on the SPL)

A **single** control `0x11` + bulk stream works (e.g. 753664 B in ~0.4 s at
~1.8 MB/s). A **second** `0x11` fails no matter what: `clear_halt(0x02)`,
`usb_reset`, or an interleaved `RUN_IN_ADDR` do not re-arm the channel. Only a
real power-cycle re-arms it.

---

## 10. `RUN_IN_ADDR` must set `KEEP_POWER_ON`

The data is `addr` LE **with `byte0 |= 0x10`** (`AM_RUNNING_FLAGS_KEEP_POWER_ON`).
Without it the PHY is powered off after the jump and the gadget vanishes.

---

## 11. Do not `RUN` at an address that is not the blob's link address

Loading the FIP at `0xd9010000` and running it there executes code at a wrong
base; it can poke MMIO registers and crash/hang the box. The DDR blob's link
address is `0xd9000000` (`DDRLoad == DDRRun`). Keep to the addresses in
`platform.conf`.

Also: `1.UBOOT.USB` is AES-CBC encrypted and only the BootROM can decrypt it,
so running the SPL into it never reaches a `v2_burning` u-boot.

---

## 12. `IDENTIFY` first, always (on modern stacks)

`TPL_CMD` / `TPL_STAT` / `BULK_CMD` are answered **only after** an
`IDENTIFY_HOST (0x20)` in the same session. The upstream `yangfl` CLI never did
this and failed with `rettemp=0`. `tools/x96flash.py` always identifies first;
`patches/yangfl-identify-first.patch` adds the fix upstream.

---

## 13. On the SPL, `TPL_STAT` is an echo, not a status

`TPL_STAT (0x31)` at `2-4-0-0` returns the first 8 bytes of the last
`TPL_CMD` (an echo). `"success"` / `"failed:.."` only exists with a real
`v2_burning` u-boot. Do not mistake the echo for success.

---

## 14. Slow guest disk can stall "Image Checking"

The Windows guest disk (thin LVM on an HDD) made the 1.4 GB image read stall.
Pre-reading the whole image into the OS cache right before launching the tool
brought "Image Checking" down to ~8 s. See `FLASH_PROCEDURE.md` §2.3.

---

## 15. "Reset after success" and the final power-cycle

If "Reset after success" is unchecked (common default), the box ends in burn
mode, still in the ROM/SPL state. It will only boot Android after a **physical**
power-cycle (jack unplug). `uhubctl` alone is not enough (§5).

---

## 16. Electrical / cabling notes

- The box is powered by its own 5 V jack; USB VBUS switching is ineffective for
  reset (§5). Use a good, short USB cable - marginal cables cause
  `-71`/`-110` enumeration noise that mimics a wedged controller.
- The Intel EHCI controller (`1C2D`) sits behind the PCH hub (`8087:0024`), so
  the box is seen on `1-1.2` (`<hub>-port2`) when on the host. Note the actual
  port for `uhubctl`.
- On the host, `lsusb` may show the box but `dmesg` keeps printing
  `new high-speed USB device number N` + `descriptor read/64, error -110`
  in a loop: that is a wedged gadget, not a cable problem.

---

## 17. Keep the tools small and single-purpose

Most of the lost time came from re-testing hypotheses (password gate, media
channel, `burn_board`, `cmd_in_mem`) against an already-degraded box. Once a
request is known to wedge, never issue it on a box you cannot physically
power-cycle. `x96flash.py` marks such requests clearly and refuses the
dangerous ones unless you call them explicitly.
