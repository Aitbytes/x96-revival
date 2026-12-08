# eMMC partition table (TX3-mini S905W)

Extracted from the `partitions` node of the DTB (`2._aml_dtb.PARTITION`,
entry `lxg_182p_g1`). The DTB gives **sizes**, not absolute offsets: the
bootloader computes offsets sequentially during `disk_initial` / `store`.

| # | Name | Size | Mask |
|---|------|------|------|
| 0 | `logo` | 0x02000000 (32 MB) | 0x01 |
| 1 | `recovery` | 0x02000000 (32 MB) | 0x01 |
| 2 | `rsv` | 0x00800000 (8 MB) | 0x01 |
| 3 | `tee` | 0x00800000 (8 MB) | 0x01 |
| 4 | `crypt` | 0x02000000 (32 MB) | 0x01 |
| 5 | `misc` | 0x02000000 (32 MB) | 0x01 |
| 6 | `boot` | 0x02000000 (32 MB) | 0x01 |
| 7 | `system` | 0x80000000 (2 GB) | 0x01 |
| 8 | `cache` | 0x20000000 (512 MB) | 0x02 |
| 9 | `data` | 0xFFFFFFFF_FFFFFFFF (rest) | 0x04 |

Notes:

- The flashed entries in `commands.txt` (`_aml_dtb`, `boot`, `bootloader`,
  `logo`, `recovery`, `system.sparse`) are written **by name** by the Amlogic
  tool, not by absolute offset.
- `bootloader` is not in the DTB partition list above; it lives in the
  reserved area and contains the u-boot FIP (`8.bootloader.PARTITION`,
  753664 B).
- `12.manifest.xml` is an Android repo manifest, not a partition table.
- The `(Mask)` column is the eMMC attribute mask used by the bootloader; only
  meaningful together with the bootloader's own partition table.

Reproduce:

```bash
# entry 1 ("lxg_182p_g1") starts at 0x800, size 0xA800
dd if=2._aml_dtb.PARTITION of=board.dtb bs=1 skip=$((0x800)) count=$((0xA800))
dtc -I dtb -O dts board.dtb -o board.dts
grep -nA40 'partitions' board.dts
```
