# Firmware notes - TX3-mini / X96 mini (S905W)

Notes on the Android firmware image used for the recovery. The image itself is
**not** in this repo (copyright). This directory only documents its layout so
you can reproduce the flash with your own vendor image.

---

## 1. Image

```
android_tv_tx3-mini_s905w/TX3Mini-20181210.img    1 396 130 748 bytes
fw/u-boot.bin.fip                                   753 664 bytes
```

`u-boot.bin.fip` = `0.DDR.USB` (49 152 B) + `1.UBOOT.USB` (704 512 B),
i.e. the bootloader blob.

## 2. Unpacked layout (`fw/unpacked/`)

The Amlogic image is a sequence of typed entries. `commands.txt` gives the
order; each `*.PARTITION` has a matching `*.VERIFY` (48-byte SHA1 record).

| # | File | Size | Type |
|---|------|------|------|
| 0 | `0.DDR.USB` | 49152 | DDR init blob (`@AML` + 16-byte signature) |
| 1 | `1.UBOOT.USB` | 704512 | encrypted u-boot (`AMLC` magic, AES-CBC) |
| 2 | `2._aml_dtb.PARTITION` | 88064 | device-tree container (`AML_`, not raw FDT) |
| 3 | `3._aml_dtb.VERIFY` | 48 | SHA1 |
| 4 | `4.aml_sdc_burn.UBOOT` | 754176 | SD-card burn u-boot |
| 5 | `5.aml_sdc_burn.ini` | 602 | SD-card burn script |
| 6 | `6.boot.PARTITION` | 9486336 | Android boot (kernel+ramdisk) |
| 8 | `8.bootloader.PARTITION` | 753664 | u-boot FIP |
| 10 | `10.logo.PARTITION` | 1218240 | boot logo |
| 12 | `12.manifest.xml` | 75892 | Android repo manifest |
| 13 | `13.meson1.dtb` | 88064 | platform DTB |
| 14 | `14.platform.conf` | 202 | platform config (see below) |
| 15 | `15.recovery.PARTITION` | 13592576 | recovery |
| 17 | `17.system.PARTITION.sparse` | 1369396032 | Android `system`, **sparse** format |
| 18 | `18.system.VERIFY` | 48 | SHA1 |

`commands.txt` (verbatim) is in this directory.

## 3. `platform.conf` (S905W, Platform 0x0811)

```
Platform:0x0811
DDRLoad:0xd9000000
DDRRun:0xd9000000
UbootLoad:0x200c000
UbootRun:0xd9000000
Control0=0xd9000000:0x000000b1
Control1=0xd9000000:0x00005183
Encrypt_reg:0xc8100228
bl2ParaAddr=0xd900c000
```

## 4. The DTB is an `AML_` container

`2._aml_dtb.PARTITION` is **not** a raw FDT:

```
offset 0x00 : "AML_" | version=2 | count=2
entry 1 : name[48] "lxg_182p_g1"  offset=0x800   size=0xA800
entry 2 : name[48] "lxg_182p_g2"  offset=0xB000  size=0xA800
offset 0x800 : standard FDT magic  d0 0d fe ed ...
```

Extract the FDT (`dd` at the entry offset) then decompile with `dtc -I dtb -O
dts`. The `partitions` node gives the sizes (offsets are computed sequentially
by the bootloader). See `partitions.md`.

## 5. How to unpack your own image

The official tool's `AmlImagePack.dll` / `USB_Burning_Tool.exe` parse the
image. On Linux you can cut it with the entry table produced by the tool's
`cmd.txt`, or use the Amlogic `update` reconstruction in
`yangfl/amlogic-update`. The `commands.txt` embedded in the image is the
authoritative order.

## 6. Verify records

Each `*.VERIFY` is a 48-byte SHA1 record matched against the corresponding
partition. During the successful flash, the tool printed:

```
system.PARTITION  verify sha1sum 6adbd9e5...   (transfer complete)
bootloader        verify sha1sum f514ce53...   (ItemSize 753664)
```
