# The Amlogic "WorldCup" USB protocol

Consolidated specification of the Amlogic USB burning protocol (VID:PID
`1b8e:c003`), as reverse-engineered during the recovery of a bricked
**X96 mini / S905W** box. It covers the three firmware stages a box can expose
over USB:

```
BootROM (BL1)          IDENTIFY 0-7-0-16   -> AMLC romboot handshake
SPL / BL2 (eMMC)       IDENTIFY 2-4-0-0    -> aml_tiny_usbtool (memory ops)
u-boot + v2_burning    IDENTIFY 2-x-x-x    -> media channel + partition flash
```

Sources cross-checked to build this document:

- Official `USB_Burning_Tool v2.2.4` binaries (extracted from the Inno Setup
  installer): `AmlLibusb.dll`, `UsbRomDrv.dll`, `AmlUsbScanX3.dll`,
  `AmlImagePack.dll`, `USB_Burning_Tool.exe`.
- Open-source reconstruction `yangfl/amlogic-update` (legacy 2018 protocol).
- Device-side Amlogic **u-boot** source: `drivers/usb/gadget/v2_burning/`
  ("USB Burning Tool V2") and `drivers/usb/gadget/aml_tiny_usbtool/`.
- Live measurements on an X96 mini (S905W, `bcdDevice 0x20`, `GX-CHIP`).
- TX3-mini S905W firmware: `commands.txt`, `platform.conf`, `0.DDR.USB`,
  `1.UBOOT.USB`, `8.bootloader.PARTITION`.

> See `GOTCHAS.md` before writing anything: several requests **wedge** the
> device at the SPL stage.

---

## 1. USB descriptor

```
VID:PID   = 1b8e:c003        (Amlogic "WorldCup" / GX-CHIP)
bcdDevice = 0x0020           (0x0007 on a wedged unit)
Interface 0, class 0xFF      (vendor-specific)
  EP 0x81  Bulk IN   512 bytes
  EP 0x02  Bulk OUT  512 bytes
```

Control transfers:
`bmRequestType 0x40` = OUT | VENDOR | device, `0xC0` = IN | VENDOR | device.
For raw memory ops, `wValue`/`wIndex` encode the address (high/low 16 bits).

---

## 2. Request codes (`bRequest`)

| Code | Name | Role |
|------|------|------|
| `0x01` | `WRITE_MEM` | write <= 64 B to a raw address |
| `0x02` | `READ_MEM` | read <= 64 B from a raw address |
| `0x03` | `FILL_MEM` | fill memory (pairs of addr/value u32) |
| `0x04` | `MODIFY_MEM` | read/AND/OR/copy memory (opcode = `wValue`) |
| `0x05` | `RUN_IN_ADDR` | jump to an address |
| `0x06` / `0x07` | `WRITE_AUX` / `READ_AUX` | AUX registers |
| `0x11` | `WR_LARGE_MEM` | bulk write + 16-byte control header |
| `0x12` | `RD_LARGE_MEM` | bulk read  + 16-byte control header |
| `0x20` | `IDENTIFY_HOST` | firmware version (4 or 8 bytes) |
| `0x30` | `TPL_CMD` | device command (text) |
| `0x31` | `TPL_STAT` | status of the last `TPL_CMD` |
| `0x32` | `DOWNLOAD` | v2 media write channel |
| `0x33` | `UPLOAD` | v2 media read channel |
| `0x34` | `BULK_CMD` | text command, reply on bulk IN |
| `0x35` | `PASSWORD` | chip unlock (3 failures -> reboot) |
| `0x50` / `0x60` | AMLC START / AMLC CMD4 (`AM_REQ_START` / `AM_REQ_CMD4`) | BootROM romboot handshake |

---

## 3. Stage support matrix (measured)

| Request | BootROM `0-7-0-16` | SPL `2-4-0-0` | full u-boot `v2_burning` |
|---------|:---:|:---:|:---:|
| `IDENTIFY 0x20` | yes | yes | yes |
| `WR_LARGE_MEM 0x11` | yes (ACK) | yes | yes |
| `RD_LARGE_MEM 0x12` | ACK | **timeout -> wedge** | yes |
| `WRITE_MEM 0x01` | yes | untested | yes |
| `READ_MEM 0x02` | untested | **timeout -> wedge** | yes |
| `RUN_IN_ADDR 0x05` | yes | yes (survives) | yes |
| `TPL_CMD 0x30` | **timeout** | ACK; `TPL_STAT` = echo of the cmd | yes |
| `TPL_STAT 0x31` | **timeout** | 8-byte echo (no status) | `"success"` / `"failed:.."` |
| `DOWNLOAD 0x32` | **timeout** | **timeout -> wedge** | yes |
| `UPLOAD 0x33` | **timeout** | **timeout -> wedge** | yes |
| `BULK_CMD 0x34` | **timeout** | ACK, bulk IN halted (EPIPE) | yes |
| `PASSWORD 0x35` | **timeout** | **timeout -> wedge** | yes |
| AMLC `0x50/0x60` | yes | **timeout** | n/a |

> **The SPL is `aml_tiny_usbtool`, not `v2_burning`.** It has no media channel,
> no real `TPL_STAT`, and no `mmc` download path. That is why the pure-Linux
> route could load RAM but never proved a persistent eMMC write, and why the
> successful flash was finally done with the official tool from the BootROM
> stage.

---

## 4. `IDENTIFY_HOST` (0x20, IN)

Returns `[major, minor, stage_major, stage_minor, ...]`:

- `00 07 00 10 00 00 00 00` -> **`0-7-0-16`**, BootROM (SoC BL1).
- `02 04 00 00 00 01 00 00` -> **`2-4-0-0`**, SPL/BL2 loaded from eMMC.

Extra bytes (v2): `id[5] == 1` -> password required; `id[6]`/`id[7]` -> page-map
support. `USB_Burning_Tool` treats `id[0] >= 2 && id[3] == 0` as
"supports romboot" and will load a u-boot into RAM.

---

## 5. `TPL_CMD` (0x30) / `TPL_STAT` (0x31)

`TPL_CMD` buffer is 68 bytes but **only the first 64 are sent**:

```
data[0..63] = text command (NUL-terminated)
wValue      = u16(data[64..65])   # 0 for text commands
wIndex      = u16(data[66..67])   # 1 = u-boot/v2 command, 0 = "burn" sub-code
```

`TPL_STAT` (IN, `wValue`/`wIndex` = 4-byte selector, return <= 512 B) returns
`_resultInfo`: `"success"` or `"failed:<msg>"`.

---

## 6. Raw memory operations

| Request | Encoding |
|---------|----------|
| `WRITE_MEM 0x01` | OUT, `wValue=addr>>16`, `wIndex=addr&0xffff`, data <= 64 B |
| `READ_MEM 0x02` | IN, same addressing, length <= 64 B |
| `FILL_MEM 0x03` | OUT, data = sequence of `<u32 addr><u32 value>` |
| `MODIFY_MEM 0x04` | OUT, `wValue=opcode`, data = `<mem><data><mask><mem2>` |
| `RUN_IN_ADDR 0x05` | OUT, `wValue=addr>>16`, `wIndex=addr&0xffff`, data = `addr` LE **with byte0 \|= 0x10** (`KEEP_POWER_ON`, otherwise the PHY is powered off) |

---

## 7. `WR_LARGE_MEM` (0x11) / `RD_LARGE_MEM` (0x12)

Control (16-byte header) then bulk transfer on `EP 0x02` (OUT) / `EP 0x81` (IN):

```
header = <I addr> <I size> <I cksum16> <I seq>     (LE)
control: OUT req=0x11, wValue=bulkSize, wIndex=nBlocks, wLength=16
```

- `wValue` = block size (e.g. `0x1000`), `wIndex` = number of blocks.
- The device reads `addr = data[0..3]`, `size = data[4..7]`, then streams.
- **The checksum is computed per <= 64 KiB piece**, not over the whole file:

```c
bulkSize = aml_min(transferSize, 0x10000);
cksum    = checksum((u16 *)buffer, bulkSize);   // 16-bit one's complement
```

`checksum_add` = 16-bit one's-complement sum of little-endian 16-bit words (a
single trailing byte is added as-is). `checksum_64k` (media channel) = sum of
little-endian 32-bit words.

A whole-file checksum makes the device stall after the first 512-byte packet
and wedge.

---

## 8. AMLC romboot handshake (BootROM only)

Ported from `yangfl/AmlLibusb.cpp`:

1. `OUT req=0x50, wValue=0x0200` -> the device sends an 18-byte CBW on bulk IN.
2. CBW: `rt = cbw[17]`; `seq = u32[4..8]`, `dataSize = u32[8..12]`,
   `offset = u32[12..16]`, `doCksum = (cbw[16] & 1) == 0`.
3. Reply `"OKAY"` (12 zero bytes), then for each 64 KiB chunk:
   `OUT req=0x60, wValue=(done>>9)`, `wIndex=bs-1`, write chunk, read 16-byte
   CSW (`"OKAY"`).
4. Finish with `OUT req=0x60` and a 512-byte packet beginning `"AMLS"` +
   `<seq><cksum><0>`; read the final CSW.
5. `rt == 1` -> BL2 END (the u-boot TPL is about to start).

The `fip` blob is `0.DDR.USB || 1.UBOOT.USB` (== `u-boot.bin.fip`).

---

## 9. v2 media channel (`DOWNLOAD` 0x32 / `UPLOAD` 0x33)

`DOWNLOAD` control: `wValue=blkLen`, `wIndex=nBlk`, `wLength=0x20`, data =
`CmdData_WriteMedia`:

```
u32 retryTimes;          // 0, then 1, 2
u32 userDataLen;         // <= 0x10000
u32 sequenceNo;
u32 dataCheckSum;
u16 dataCheckAlgorithm;  // 0x00EE none, 0x00EF addsum, 0x00F0 crc32
u16 bulkInAckLen;        // 0x200
u8  reserve[12];
```

Then bulk OUT the data on `EP 0x02`; read the reply on `EP 0x81` (`"OK!!"`, or
`"Continue:32"` = not finished). The v2.2.4 layout observed on hardware:

```
[0..3]  retry       [4..7]  len        [8..11] checksum_64K(chunk)
[12..15]= 16*chunkIndex     [16..17]= 0x00EF   [18..19]= 0x0100
control: wValue=1, wIndex=0xFFFF
```

---

## 10. Device command interpreter (`optimus_working`)

Sent as the ASCII payload of `TPL_CMD` (`wIndex=1`) or `BULK_CMD` (`wIndex=2`):

| Command | Effect |
|---------|--------|
| `disk_initial <erase>` | init eMMC/NAND (`erase=1` wipes) |
| `bootloader_is_old` | was the TPL loaded from USB? |
| `erase_bootloader` | wipe the bootloader |
| `download <media> <name> <fmt> 0x<size>` | start a media download |
| `upload   <media> <name> <fmt> 0x<size>` | start a media upload |
| `verify   <media> <name> <fmt> 0x<size>` | verify |
| `key <...>` | efuse / keys (HDCP, widevine, MAC, ...) |
| `save_setting`, `burn_complete <0\|1>`, `reset`, `poweroff`, `md`, `sha1sum`, `low_power`, `tempcontrol` | burn control |
| *anything else* | `run_command()` in the u-boot shell |

Status: `"success"` or `"failed:<message>"`. On the SPL, `TPL_STAT` only echoes
the command, so no status is available there.

---

## 11. Full flash sequence (TX3-mini image)

`commands.txt` order:

```
USB:DDR:normal:0.DDR.USB
USB:UBOOT:normal:1.UBOOT.USB
PARTITION:_aml_dtb:normal:2._aml_dtb.PARTITION
VERIFY:_aml_dtb:normal:3._aml_dtb.VERIFY
UBOOT:aml_sdc_burn:normal:4.aml_sdc_burn.UBOOT
ini:aml_sdc_burn:normal:5.aml_sdc_burn.ini
PARTITION:boot:normal:6.boot.PARTITION
...
PARTITION:system:sparse:17.system.PARTITION.sparse
VERIFY:system:normal:18.system.VERIFY
```

PC flow:

```
IDENTIFY
-> (if romboot) load DDR+UBOOT into RAM (WR_LARGE_MEM + RUN_IN_ADDR, or AMLC)
-> disk_initial 0
-> for each partition: download <type> <name> <fmt> 0x<size> + media channel
-> verify <type> <name> <fmt> 0x<size>
-> save_setting
-> burn_complete / reset
```

---

## 12. `platform.conf` memory map (S905W, Platform 0x0811)

```
DDRLoad=0xd9000000    DDRRun=0xd9000000
UbootLoad=0x200c000   UbootRun=0xd9000000
Control0=0xd9000000:0x000000b1
Control1=0xd9000000:0x00005183
Encrypt_reg=0xc8100228
bl2ParaAddr=0xd900c000
```

`0.DDR.USB` (49152 B) starts with a 16-byte signature then `@AML`;
`1.UBOOT.USB` (704512 B) starts with `AMLC`. `u-boot.bin.fip` (753664 B) is
their concatenation and equals `8.bootloader.PARTITION`. `1.UBOOT.USB` is
AES-CBC encrypted (`AES-CBC 2018/10/08 11:02:54`); only the BootROM stage can
decrypt it, which is why the SPL cannot chain into it.

---

## 13. Observed lifecycle / timeouts

`usb_parameter_init()` sets `time_out_val` (`USB_ROM_LONE_TIMEOUT` 5 s, or
`USB_ROM_SHORT_TIMEOUT` 30 ms) and `need_check_timeout = 1`. **The first
`IDENTIFY_HOST` clears `need_check_timeout`**: after identification the session
no longer expires. On expiry `usb_pcd_irq()` returns 2 and powers off the PHY
(`dwc_otg_power_off_phy()`), which is one cause of the gadget "disappearing".

The box boots (after power-up) into the SPL `2-4-0-0`; the BootROM window
`0-7-0-16` exists only for < 1 s right after power-on (and needs the
toothpick/reset held on some revisions to be reached at all).

---

## 14. PC API: legacy vs v2.2.4

The wire contract is identical; only the API grows:

| | yangfl (2018) | v2.2.4 |
|---|---|---|
| IDENTIFY 0x20 | `IN 0,0,len` | identical |
| TPL_CMD 0x30 | `OUT wv=buf[64..65], wi=buf[66..67], 64 B` | identical |
| TPL_STAT 0x31 | `IN ...` | identical |
| WRITE_MEDIA 0x32 | `OUT wv=1, wi=0xFFFF, 32 B` | identical |
| READ_MEDIA 0x33 | `IN` | identical |
| BULK_CMD 0x34 | `OUT wv=0, wi=2, 64 B` | identical |

Differences: `usbDeviceIoControl` goes from 8 args (32 B) to 11 args (44 B);
`usbReadFile` from 5 to 8; `UsbRomDrv` splits `AmlUsbBulkCmd` and adds
`AmlReadBulkStatus` (loops over `"Continue:34"` until `"success"`); new IOCTLs
`IOCTL_BULK_CMD_1`=0x0814, `IOCTL_BULK_CMD_2`=0x0815; the command stem moves
from `UsbRomDrv.dll` into the exe, driven by `cmd.txt`
(`license/cmd.txt`) with `disk` / `status_wait_seconds` / `verify_path`.

---

## 15. The installer is not packed

`Amlogic_USB_Burning_Tool_v2.2.4.exe` is an **Inno Setup 5.5.0 (Unicode)**
installer. The "high entropy blob" is just its LZMA payload - no packer, no
encryption:

```bash
innoextract -l Amlogic_USB_Burning_Tool_v2.2.4.exe
innoextract -e -d out Amlogic_USB_Burning_Tool_v2.2.4.exe
```

The extracted DLLs match the installed ones bit-for-bit (md5). Build paths
(from `crash.dmp`): `D:\BurnTool\V2\...`, `AmlUSBBurning v2.0.73`.

---

## References

- `docs/GOTCHAS.md`, `docs/FLASH_PROCEDURE.md`, `docs/TROUBLESHOOTING.md`
- `tools/x96flash.py` - runnable implementation of everything above
- `firmware-notes/` - image layout, `commands.txt`, `platform.conf`
- `patches/yangfl-identify-first.patch` - identify-first fix for
  `yangfl/amlogic-update`
