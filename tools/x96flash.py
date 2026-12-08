#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""x96flash.py - Amlogic "WorldCup" USB romboot + flasher (S905W / S905X).

This is the consolidated, hardened tool. It merges the two prototypes that
were written during the recovery night:

  * ``re2/x96flash.py``   - the working flasher (romboot / bl2_boot / flash /
    chase, single handle, per-piece checksum, v2.2.4 media channel);
  * ``re2/aml_usb_tool.py`` - the low level pyusb wrapper (identify, tplcmd,
    bulkcmd, mread/mwrite, raw).

Hard rules learned on real hardware (see ``docs/GOTCHAS.md``):

  * Keep EXACTLY ONE pyusb handle open. Opening two handles makes the 2nd
    SET_CONFIGURATION fail and every bulk transfer return EBUSY (errno 16):
    the infamous "Resource busy". The safe dance is
    open -> reset -> close -> reopen -> claim_interface(0) -> IDENTIFY.
  * ``WR_LARGE_MEM`` (0x11) checksums the data PER <=64 KiB piece, not for the
    whole file. A whole-file checksum makes the device stall after the first
    512-byte packet and wedge.
  * The SPL (IDENTIFY ``2-4-0-0``) only supports IDENTIFY, WR_LARGE_MEM and
    TPL_CMD(echo). It does NOT support RD_LARGE_MEM, READ_MEM, the media
    channel or the AMLC romboot handshake. Any unsupported request wedges the
    gadget: it then needs a power-cycle (physical if the box has its own DC
    jack; ``powercycle`` over USB only works when the box is bus-powered).
  * The BootROM window (IDENTIFY ``0-7-0-16``) is <1 s after power-on. It is
    the stage where the AMLC ``bl2_boot`` handshake works.

Subcommands:
  identify       IDENTIFY_HOST and print the version (ROM or SPL).
  bl2-boot       AMLC romboot handshake from the BootROM window.
  romboot        Load 0.DDR.USB + 1.UBOOT.USB into RAM and run them (SPL/ROM).
  flash          Flash the partitions assuming a full u-boot is running.
  chase          Wait for the box, romboot it, then flash it.
  powercycle     Toggle the USB port power (uhubctl, with a sysfs fallback).
  tplcmd TEXT    Send a TPL_CMD and print the status.
  bulkcmd TEXT   Send a BULK_CMD and print the bulk reply.
  mread          Read a media/partition over the v2 upload channel.
  mwrite         Write a file over the v2 download channel.

Usage examples:
  x96flash.py identify
  x96flash.py --dry-run flash
  x96flash.py --fw-dir /path/to/fw/unpacked flash
  x96flash.py bl2-boot --fip /path/to/u-boot.bin.fip
  x96flash.py chase 240
  x96flash.py powercycle --off 5

Exit codes:
  0 success | 1 no device | 2 USB error | 3 usage/environment error
  130 interrupted
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import struct
import subprocess
import sys
import time
from typing import Optional, Tuple

# ---------------------------------------------------------------------------
# Constants - protocol
# ---------------------------------------------------------------------------

#: USB identity of the Amlogic "WorldCup" gadget (BootROM / SPL / u-boot).
VID, PID = 0x1B8E, 0xC003
EP_IN, EP_OUT = 0x81, 0x02  # bulk endpoints (512-byte max packet)

#: bmRequestType values
REQ_OUT = 0x40  # OUT | VENDOR | device
REQ_IN = 0xC0   # IN  | VENDOR | device

#: vendor requests (bRequest)
AM_REQ_WRITE_MEM = 0x01   # write <=64 B
AM_REQ_READ_MEM = 0x02    # read  <=64 B
AM_REQ_FILL_MEM = 0x03    # fill memory
AM_REQ_MODIFY_MEM = 0x04  # read/AND/OR/copy memory (opcode = wValue)
AM_REQ_RUN_IN_ADDR = 0x05 # jump to an address
AM_REQ_WRITE_AUX = 0x06   # AUX register write
AM_REQ_READ_AUX = 0x07    # AUX register read
AM_REQ_WR_LARGE_MEM = 0x11  # bulk write + 16-byte control header
AM_REQ_RD_LARGE_MEM = 0x12  # bulk read  + 16-byte control header
AM_REQ_IDENTIFY_HOST = 0x20  # firmware version (4 or 8 bytes)
AM_REQ_TPL_CMD = 0x30     # device command (text)
AM_REQ_TPL_STAT = 0x31    # last TPL command status
AM_REQ_DOWNLOAD = 0x32    # v2 media write channel
AM_REQ_UPLOAD = 0x33      # v2 media read channel
AM_REQ_BULKCMD = 0x34     # text command, reply on bulk IN
AM_REQ_PASSWORD = 0x35    # unlock chip
AM_REQ_START = 0x50       # AMLC romboot start (BootROM only)
AM_REQ_CMD4 = 0x60        # AMLC romboot data chunk (BootROM only)

#: tunables
BULK_BLOCK = 0x1000   # 4 KiB bulk block used by the official tool
PIECE_SIZE = 0x10000  # 64 KiB max per WR_LARGE_MEM control (per-piece cksum)
MEDIA_CHUNK = 0x10000 # 64 KiB per media download chunk
CMD_BUFF = 512        # device command buffer size

#: media checksum algorithms
CKC_NONE, CKC_ADDSUM, CKC_CRC32 = 0x00EE, 0x00EF, 0x00F0

#: S905W platform memory map (from platform.conf)
DDR_LOAD = 0xD9000000
DDR_RUN = 0xD9000000
UBOOT_LOAD = 0x0200C000
UBOOT_RUN = 0xD9000000
BL2_PARA_ADDR = 0xD900C000

#: u-boot load/run address candidates, tried in order
UBOOT_ADDR_CANDIDATES = [
    (UBOOT_LOAD, UBOOT_RUN),
    (0x20000000, 0x20000000),
    (DDR_LOAD, DDR_RUN),
]

#: partitions of the TX3-mini image, in commands.txt order
PARTS = [
    ("_aml_dtb",  "2._aml_dtb.PARTITION",        "normal"),
    ("boot",      "6.boot.PARTITION",            "normal"),
    ("bootloader","8.bootloader.PARTITION",      "normal"),
    ("logo",      "10.logo.PARTITION",           "normal"),
    ("recovery",  "15.recovery.PARTITION",       "normal"),
    ("system",    "17.system.PARTITION.sparse",  "sparse"),
]

#: default firmware locations (override with --fw-dir / --fip or env vars)
DEFAULT_FW_DIR = os.environ.get("X96_FW_DIR", "fw/unpacked")
DEFAULT_FIP = os.environ.get("X96_FIP", "fw/u-boot.bin.fip")

#: default USB hub location / port for power cycling (uhubctl)
DEFAULT_HUB = os.environ.get("X96_HUB", "1-1")
DEFAULT_HUB_PORT = int(os.environ.get("X96_HUB_PORT", "2"))

#: exit codes
EXIT_OK = 0
EXIT_NO_DEVICE = 1
EXIT_USB_ERROR = 2
EXIT_USAGE = 3

log = logging.getLogger("x96flash")

# pyusb is imported lazily so that --help and --dry-run work without it.
try:  # pragma: no cover - import probe
    import usb.core
    import usb.util
except ImportError:  # pragma: no cover
    usb = None  # type: ignore

PYUSB_HINT = (
    "pyusb is required to talk to the device. Install it with e.g.\n"
    "    pip install pyusb            # and a libusb backend\n"
    "  or: nix-shell -p \"python3.withPackages(ps: [ ps.pyusb ])\""
)


class WedgeError(Exception):
    """The gadget stopped answering: it needs a power-cycle."""


class BackendError(Exception):
    """No libusb backend available for pyusb."""


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def setup_logging(verbose: bool, logfile: Optional[str]) -> None:
    """Configure a timestamped, structured logger (stderr + optional file)."""
    level = logging.DEBUG if verbose else logging.INFO
    log.setLevel(logging.DEBUG)
    log.handlers.clear()

    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")

    sh = logging.StreamHandler(sys.stderr)
    sh.setLevel(level)
    sh.setFormatter(fmt)
    log.addHandler(sh)

    if logfile:
        fh = logging.FileHandler(logfile)
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(fmt)
        log.addHandler(fh)


# ---------------------------------------------------------------------------
# Checksums (match Amlogic u-boot / USB_Burning_Tool)
# ---------------------------------------------------------------------------

def checksum_add(data: bytes) -> int:
    """16-bit one's-complement sum of little-endian 16-bit words.

    Used by WR_LARGE_MEM (0x11) per <=64 KiB piece. An odd trailing byte is
    added as-is, matching ``checksum()`` in the Amlogic code.
    """
    c = 0
    n = len(data)
    for i in range(0, n - 1, 2):
        c += data[i] | (data[i + 1] << 8)
    if n & 1:
        c += data[-1]
    c = (c >> 16) + (c & 0xFFFF)
    c = (c >> 16) + (c & 0xFFFF)
    return (~c) & 0xFFFF


def checksum_64k(data: bytes) -> int:
    """32-bit sum of little-endian 32-bit words (media channel checksum)."""
    c = 0
    n = len(data)
    for i in range(0, n - 3, 4):
        c += (data[i] | (data[i + 1] << 8) |
              (data[i + 2] << 16) | (data[i + 3] << 24))
    r = n & 3
    b = n - r
    if r == 1:
        c += data[b]
    elif r == 2:
        c += data[b] | (data[b + 1] << 8)
    elif r == 3:
        c += data[b] | (data[b + 1] << 8) | (data[b + 2] << 16)
    return c & 0xFFFFFFFF


# ---------------------------------------------------------------------------
# Device handle management
# ---------------------------------------------------------------------------

def _require_pyusb() -> None:
    if usb is None:
        raise SystemExit(f"{PYUSB_HINT}\n(error: module 'usb' not found)")


def find_device():
    """Return the WorldCup device if enumerated, else None."""
    _require_pyusb()
    try:
        return usb.core.find(idVendor=VID, idProduct=PID)
    except usb.core.USBError:
        raise
    except ValueError as e:
        # pyusb raises NoBackendError (a ValueError) when libusb is missing.
        raise BackendError(
            "no libusb backend available (%s). Install libusb-1.0, e.g.\n"
            "    nix-shell -p libusb1       # or: apt install libusb-1.0-0\n"
            "  then re-run." % (e,)
        ) from e


def _claim(d) -> None:
    """Detach the kernel driver (if any) and claim interface 0."""
    try:
        d.detach_kernel_driver(0)
    except Exception:
        pass
    try:
        usb.util.claim_interface(d, 0)
    except Exception:
        pass


def identify(d, timeout: int = 2500) -> Optional[bytes]:
    """IDENTIFY_HOST (0x20). Returns the raw bytes or None on error."""
    try:
        return bytes(d.ctrl_transfer(REQ_IN, AM_REQ_IDENTIFY_HOST, 0, 0, 8,
                                     timeout=timeout))
    except usb.core.USBError:
        return None


def version_str(r: Optional[bytes]) -> Optional[str]:
    if not r or len(r) < 4:
        return None
    return "%d-%d-%d-%d" % (r[0], r[1], r[2], r[3])


#: runtime options set by main() from the CLI (--timeout, --no-reset)
_RUNTIME_OPTS = {"timeout": 2500, "do_reset": True}


def open_device(timeout: Optional[int] = None,
                do_reset: Optional[bool] = None,
                tries: int = 4):
    """Open a single, clean handle to the gadget.

    The one-handle dance matters: reset the device, dispose, reopen, claim,
    then confirm with IDENTIFY. Never keep two handles alive at once.
    """
    if timeout is None:
        timeout = _RUNTIME_OPTS["timeout"]
    if do_reset is None:
        do_reset = _RUNTIME_OPTS["do_reset"]
    _require_pyusb()
    for _ in range(tries):
        d = find_device()
        if d is None:
            time.sleep(0.4)
            continue
        if do_reset:
            try:
                d.reset()
            except usb.core.USBError as e:
                log.debug("reset: %s", e)
        try:
            usb.util.dispose_resources(d)
        except Exception:
            pass
        del d
        time.sleep(1.0)
        d = find_device()
        if d is None:
            continue
        _claim(d)
        if identify(d, timeout) is not None:
            return d
        try:
            usb.util.dispose_resources(d)
        except Exception:
            pass
        del d
        time.sleep(0.4)
    return None


def wait_device(secs: float, timeout: int = 2500):
    """Poll for re-enumeration until `secs` elapse. Returns (dev, identify)."""
    deadline = time.time() + secs
    while time.time() < deadline:
        d = find_device()
        if d is not None:
            _claim(d)
            r = identify(d, timeout)
            if r is not None:
                return d, r
            try:
                usb.util.dispose_resources(d)
            except Exception:
                pass
        time.sleep(0.4)
    return None, None


def _looks_wedged(exc: BaseException) -> bool:
    """Heuristic: errno 5 (EIO), 16 (EBUSY), 19 (ENODEV), 110 (ETIMEDOUT)."""
    errno = getattr(exc, "errno", None)
    return errno in (5, 16, 19, 110)


def wedge_guard(exc: BaseException) -> None:
    """Turn a USB error into a WedgeError with an actionable message."""
    if _looks_wedged(exc):
        raise WedgeError(
            "device stopped answering (USB error: %s). The gadget is wedged.\n"
            "  * If the box is BUS-POWERED run:  x96flash.py powercycle --off 5\n"
            "  * If the box has its own DC jack, uhubctl cannot reset the SoC:\n"
            "    UNPLUG the 5 V jack for ~30 s, then re-run." % (exc,)
        ) from exc
    raise


# ---------------------------------------------------------------------------
# Low-level transfers
# ---------------------------------------------------------------------------

def ctrl_out(d, req: int, wvalue: int = 0, windex: int = 0,
             data: bytes = b"", timeout: int = 3000):
    return d.ctrl_transfer(REQ_OUT, req, wvalue, windex, data, timeout=timeout)


def ctrl_in(d, req: int, wvalue: int = 0, windex: int = 0,
            length: int = 64, timeout: int = 3000) -> bytes:
    return bytes(d.ctrl_transfer(REQ_IN, req, wvalue, windex, length,
                                 timeout=timeout))


def write_mem(d, addr: int, data: bytes):
    """WRITE_MEM (0x01): write <=64 bytes to a raw address."""
    return ctrl_out(d, AM_REQ_WRITE_MEM, (addr >> 16) & 0xFFFF, addr & 0xFFFF,
                    data)


def read_mem(d, addr: int, length: int) -> bytes:
    """READ_MEM (0x02): read <=64 bytes from a raw address."""
    return ctrl_in(d, AM_REQ_READ_MEM, (addr >> 16) & 0xFFFF, addr & 0xFFFF,
                   length)


def run_in_addr(d, addr: int):
    """RUN_IN_ADDR (0x05): jump to `addr`.

    Data is the address in LE with byte0 |= 0x10 (KEEP_POWER_ON), as done by
    AmlLibusb.cpp.
    """
    return ctrl_out(d, AM_REQ_RUN_IN_ADDR, (addr >> 16) & 0xFFFF,
                    addr & 0xFFFF, struct.pack("<I", addr | 0x10), timeout=3000)


def write_large_mem(d, addr: int, data: bytes,
                    bulk: int = BULK_BLOCK) -> int:
    """WR_LARGE_MEM (0x11): bulk-write `data` at `addr`.

    The official tool splits the payload into <=64 KiB pieces and computes the
    16-bit checksum of EACH piece. Control header (16 bytes):

        <I addr> <I size> <I cksum> <I seq>

    then bulk OUT on EP 0x02, in <=`bulk` chunks. Returns the byte count.
    """
    total = len(data)
    off = 0
    seq = 0
    while off < total:
        piece = min(total - off, PIECE_SIZE)
        ck = checksum_add(data[off:off + piece])
        cnt = (piece + bulk - 1) // bulk
        hdr = struct.pack("<IIII", addr + off, piece, ck, seq)
        ctrl_out(d, AM_REQ_WR_LARGE_MEM, bulk, cnt, hdr, timeout=5000)
        sent = 0
        while sent < piece:
            n = min(bulk, piece - sent)
            sent += d.write(EP_OUT, data[off + sent:off + sent + n],
                            timeout=5000)
        log.debug("WR_LARGE_MEM piece %d: addr=%s size=%d ck=0x%04x",
                  seq, hex(addr + off), piece, ck)
        off += piece
        seq += 1
    return off


def read_large_mem(d, addr: int, length: int,
                   bulk: int = BULK_BLOCK) -> bytes:
    """RD_LARGE_MEM (0x12): bulk-read `length` bytes at `addr`.

    WARNING: not supported by the SPL - it wedges the device there.
    """
    hdr = struct.pack("<IIQ", addr, length, 0)
    nblk = (length + bulk - 1) // bulk
    ctrl_out(d, AM_REQ_RD_LARGE_MEM, bulk, nblk, hdr)
    return bytes(d.read(EP_IN, length, timeout=5000))


def tpl_cmd(d, text, index: int = 1):
    """TPL_CMD (0x30): send a device command.

    Buffer is 68 bytes but only the first 64 are sent. wValue = buf[64..65],
    wIndex = buf[66..67]; `index` sets the low byte of wIndex.
    """
    buf = bytearray(68)
    t = text.encode() if isinstance(text, str) else text
    buf[:min(len(t), 64)] = t[:64]
    buf[66] = index & 0xFF
    return ctrl_out(d, AM_REQ_TPL_CMD, buf[64] | (buf[65] << 8),
                    buf[66] | (buf[67] << 8), bytes(buf[:64]), timeout=5000)


def tpl_stat(d, length: int = 64) -> Optional[bytes]:
    """TPL_STAT (0x31): return the last command status (NUL-trimmed)."""
    try:
        return ctrl_in(d, AM_REQ_TPL_STAT, 0, 0, length, timeout=3000
                       ).split(b"\x00", 1)[0]
    except usb.core.USBError:
        return None


def read_bulk_status(d, timeout: int = 8000) -> Optional[bytes]:
    """Read a status reply on the bulk IN endpoint (0x81)."""
    try:
        return bytes(d.read(EP_IN, CMD_BUFF, timeout=timeout)
                     ).split(b"\x00", 1)[0]
    except usb.core.USBError:
        return None


def bulk_cmd(d, text, index: int = 2, reply_len: int = CMD_BUFF):
    """BULK_CMD (0x34): send, then read the reply on bulk IN."""
    buf = bytearray(64)
    t = text.encode() if isinstance(text, str) else text
    buf[:min(len(t), 64)] = t[:64]
    ctrl_out(d, AM_REQ_BULKCMD, 0, index, bytes(buf))
    try:
        return bytes(d.read(EP_IN, reply_len, timeout=3000)
                     ).split(b"\x00", 1)[0]
    except usb.core.USBError:
        return None


def send_cmd(d, text, via: str = "tpl") -> Optional[bytes]:
    """Send a device command and return its status/reply."""
    if via == "tpl":
        tpl_cmd(d, text, index=1)
        time.sleep(0.1)
        return tpl_stat(d)
    return bulk_cmd(d, text, index=2)


# ---------------------------------------------------------------------------
# v2 media channel (DOWNLOAD / UPLOAD)
# ---------------------------------------------------------------------------

def _media_pkt(size: int, seq: int, cksum: int, alg: int,
               acklen: int = 0x200) -> bytes:
    """CmdData_WriteMedia (32 bytes)."""
    return struct.pack("<IIIIHH12x", 0, size, seq, cksum, alg, acklen)


def media_write(d, data: bytes, chunk: int = MEDIA_CHUNK,
                alg: int = CKC_ADDSUM, timeout: int = 15000) -> int:
    """v2 DOWNLOAD (0x32): stream `data` to the current download target.

    Control: OUT req=0x32, wValue=1, wIndex=0xFFFF, 32-byte packet:

        [0..3]  retryTimes (0)
        [4..7]  userDataLen (<= 64 KiB)
        [8..11] checksum_64K(chunk)
        [12..15]= 16 * chunkIndex
        [16..17]= 0x00EF (addsum)
        [18..19]= 0x0100 (bulkInAckLen)

    then bulk OUT on EP 0x02, status read on EP 0x81 ("OK!!"). Returns bytes.
    """
    off = 0
    ci = 0
    while off < len(data):
        part = data[off:off + chunk]
        cksum = checksum_64k(part) if alg in (CKC_ADDSUM, CKC_CRC32) else 0
        pkt = _media_pkt(len(part), (16 * ci) & 0xFFFFFFFF, cksum, alg)
        ctrl_out(d, AM_REQ_DOWNLOAD, 1, 0xFFFF, pkt, timeout=5000)
        sent = 0
        while sent < len(part):
            n = min(chunk, len(part) - sent)
            sent += d.write(EP_OUT, part[sent:sent + n], timeout=timeout)
        rep = None
        for _ in range(240):
            r = read_bulk_status(d, timeout=timeout)
            if r is None:
                break
            rep = r
            if r.startswith(b"Continue:32"):
                time.sleep(0.5)
                continue
            break
        log.info("media chunk %d: len=%d reply=%r", ci, len(part), rep)
        off += len(part)
        ci += 1
    return off


def media_upload_cmd(d, addr: int, size: int, seq: int = 0) -> bytes:
    """UPLOAD (0x33): request `size` bytes at `addr`; data on bulk IN."""
    hdr = struct.pack("<IIII8x", 0, size, seq, 0)[:16]
    return ctrl_in(d, AM_REQ_UPLOAD, (size >> 16) & 0xFFFF, size & 0xFFFF, 16)


def media_read(d, addr: int, size: int, out_path: Optional[str] = None,
               chunk: int = MEDIA_CHUNK) -> bytes:
    """Read `size` bytes at `addr` over the upload channel."""
    buf = bytearray()
    got = 0
    while got < size:
        n = min(chunk, size - got)
        media_upload_cmd(d, addr + got, n)
        data = bytes(d.read(EP_IN, n, timeout=15000))
        buf.extend(data)
        got += len(data)
        log.debug("media read %d/%d", got, size)
    if out_path:
        with open(out_path, "wb") as fh:
            fh.write(buf)
        log.info("wrote %d bytes -> %s", got, out_path)
    return bytes(buf)


# ---------------------------------------------------------------------------
# AMLC romboot handshake (BootROM window only)
# ---------------------------------------------------------------------------

def bl2_boot(d, fip_path: str, timeout: int = 3000) -> bool:
    """Official AMLC/AMLS romboot handshake (BootROM 0-7-0-16).

    Ported from yangfl ``AmlLibusb.cpp`` (``_Aml_Libusb_bl2_*``). `fip_path`
    must be the concatenation 0.DDR.USB + 1.UBOOT.USB (== u-boot.bin.fip).
    Returns True when BL2 reports END (the u-boot TPL is about to start).

    NOTE: the SPL (2-4-0-0) does NOT implement 0x50/0x60 - calling this there
    just times out.
    """
    with open(fip_path, "rb") as fh:
        data = fh.read()

    while True:
        ctrl_out(d, AM_REQ_START, 0x0200, 0x0000, b"", timeout=timeout)
        cbw = bytes(d.read(EP_IN, CMD_BUFF, timeout=30000))
        if len(cbw) < 18:
            raise WedgeError("short CBW len=%d %r" % (len(cbw), cbw[:32]))
        rt = cbw[17]
        if rt == 0:
            seq = struct.unpack("<I", cbw[4:8])[0]
            data_size = struct.unpack("<I", cbw[8:12])[0]
            offset = struct.unpack("<I", cbw[12:16])[0]
            do_cks = (cbw[16] & 1) == 0
            d.write(EP_OUT, b"OKAY" + b"\x00" * 12, timeout=30000)
            cksum = 0
            done = 0
            while done < data_size:
                bs = min(data_size - done, PIECE_SIZE)
                ctrl_out(d, AM_REQ_CMD4, done >> 9, bs - 1, b"",
                         timeout=timeout)
                chunk = data[offset + done:offset + done + bs]
                d.write(EP_OUT, chunk, timeout=30000)
                csw = bytes(d.read(EP_IN, 16, timeout=30000))
                if csw[:4] != b"OKAY":
                    raise WedgeError("chunk CSW %r @off=%d" % (csw, done))
                if do_cks:
                    cksum = (cksum + checksum_64k(chunk)) & 0xFFFFFFFF
                done += PIECE_SIZE
            ctrl_out(d, AM_REQ_CMD4, offset >> 9, 0x01FF, b"", timeout=timeout)
            fin = bytearray(CMD_BUFF)
            fin[:4] = b"AMLS"
            struct.pack_into("<III", fin, 4, seq, cksum, 0)
            d.write(EP_OUT, bytes(fin), timeout=30000)
            csw = bytes(d.read(EP_IN, 16, timeout=30000))
            if csw[:4] != b"OKAY":
                raise WedgeError("fin CSW %r" % (csw,))
        elif rt == 1:
            d.write(EP_OUT, b"OKAY" + b"\x00" * 12, timeout=30000)
            return True
        else:
            raise WedgeError("bl2 error code %d" % (rt,))


# ---------------------------------------------------------------------------
# High-level romboot / flash
# ---------------------------------------------------------------------------

def load_mem_oneshot(d, addr: int, path: str, label: str,
                     dry_run: bool = False) -> int:
    """Load a file at `addr` with WR_LARGE_MEM, logging the size."""
    size = os.path.getsize(path)
    if dry_run:
        log.info("[dry-run] would WR_LARGE_MEM %s (%d B) @ %s",
                 label, size, hex(addr))
        return size
    data = open(path, "rb").read()
    log.info("WR_LARGE_MEM %s (%d B) @ %s", label, len(data), hex(addr))
    n = write_large_mem(d, addr, data)
    log.info("  wrote %d/%d bytes", n, len(data))
    return n


def romboot(d, fw_dir: str, dry_run: bool = False):
    """Load 0.DDR.USB + 1.UBOOT.USB into RAM and run them (SPL or ROM stage).

    Returns the re-enumerated device (full u-boot) or None.
    """
    ddr = os.path.join(fw_dir, "0.DDR.USB")
    uboot = os.path.join(fw_dir, "1.UBOOT.USB")
    if dry_run:
        log.info("[dry-run] romboot: %s -> %s, run %s", ddr, hex(DDR_LOAD),
                 hex(DDR_RUN))
        log.info("[dry-run] romboot: %s -> %s, run %s", uboot, hex(UBOOT_LOAD),
                 hex(UBOOT_RUN))
        return None
    for p in (ddr, uboot):
        if not os.path.isfile(p):
            raise SystemExit("missing firmware file: %s" % p)

    try:
        load_mem_oneshot(d, DDR_LOAD, ddr, "0.DDR.USB")
        log.info("RUN DDR @ %s", hex(DDR_RUN))
        run_in_addr(d, DDR_RUN)
        time.sleep(2.0)
        if identify(d) is None:
            log.info("device busy after DDR run -> wait for re-enumeration")
            d2, _ = wait_device(10)
            if d2 is None:
                d2 = open_device()
            if d2 is None:
                log.error("device lost after DDR run")
                return None
            d = d2

        loaded = False
        for load, run in UBOOT_ADDR_CANDIDATES:
            try:
                load_mem_oneshot(d, load, uboot, "1.UBOOT.USB")
                log.info("RUN UBOOT @ %s", hex(run))
                run_in_addr(d, run)
                loaded = True
                break
            except Exception as e:  # noqa: BLE001 - try the next candidate
                log.warning("uboot load/run @ %s failed: %s", hex(load), e)
                d2, _ = wait_device(10)
                if d2 is not None:
                    d = d2
        if not loaded:
            log.error("all UBOOT load addresses failed")
            return None
    except usb.core.USBError as e:
        wedge_guard(e)

    log.info("waiting for re-enumeration (full u-boot) ...")
    d2, r2 = wait_device(60)
    log.info("post-romboot IDENTIFY: %s (%s)",
             r2.hex(" ") if r2 else None, version_str(r2) if r2 else None)
    return d2


def flash(d, fw_dir: str, dry_run: bool = False) -> None:
    """Flash the partitions, assuming a full u-boot v2_burning is running."""
    if dry_run:
        log.info("[dry-run] TPL_CMD disk_initial 0")
        for name, fname, fmt in PARTS:
            path = os.path.join(fw_dir, fname)
            size = os.path.getsize(path) if os.path.isfile(path) else -1
            log.info("[dry-run]   download store %s %s 0x%x  (%s, %s)",
                     name, fmt, max(size, 0), fname,
                     "%d B" % size if size >= 0 else "MISSING")
        log.info("[dry-run] TPL_CMD burn_complete 0 ; TPL_CMD reset")
        return

    log.info("TPL_CMD disk_initial 0 ...")
    tpl_cmd(d, "disk_initial 0", 1)
    time.sleep(2)
    log.info("  bulk status: %r", read_bulk_status(d, 10000))

    for name, fname, fmt in PARTS:
        path = os.path.join(fw_dir, fname)
        if not os.path.isfile(path):
            raise SystemExit("missing firmware file: %s" % path)
        data = open(path, "rb").read()
        log.info("=== %s (%d B, %s) ===", name, len(data), fmt)
        tpl_cmd(d, "download store %s %s 0x%x" % (name, fmt, len(data)), 1)
        time.sleep(0.5)
        log.info("  ack: %r", read_bulk_status(d, 5000))
        media_write(d, data)
        tpl_cmd(d, "download get_status", 1)
        time.sleep(0.3)
        log.info("  status: %r", read_bulk_status(d, 5000))

    log.info("TPL_CMD burn_complete 0 ...")
    tpl_cmd(d, "burn_complete 0", 1)
    time.sleep(1)
    log.info("  status: %r", read_bulk_status(d, 5000))
    try:
        tpl_cmd(d, "reset", 1)
    except usb.core.USBError as e:
        log.warning("reset: %s", e)
    log.info("FLASH DONE")


# ---------------------------------------------------------------------------
# chase
# ---------------------------------------------------------------------------

def chase(minutes: float, fw_dir: str, fip: str, dry_run: bool = False) -> int:
    """Wait for the box, romboot it (ROM or SPL), then flash it."""
    if dry_run:
        log.info("[dry-run] chase for %.0f min: wait for 1b8e:c003, IDENTIFY, "
                 "bl2-boot (%s) or romboot, then flash %s", minutes, fip, fw_dir)
        return EXIT_OK

    log.info("=== chase started (%.0f min) ===", minutes)
    deadline = time.time() + minutes * 60
    while time.time() < deadline:
        d = find_device()
        if d is None:
            time.sleep(0.25)
            continue

        _claim(d)
        r = identify(d, 1500)
        if r is None:
            try:
                usb.util.dispose_resources(d)
            except Exception:
                pass
            time.sleep(0.3)
            d = open_device()
            if d is None:
                continue
            r = identify(d)
        if r is None:
            continue

        vs = version_str(r)
        log.info("device seen, IDENTIFY=%s (%s)",
                 r.hex(" ") if r else None, vs)
        try:
            if vs == "0-7-0-16":
                log.info("BootROM window caught -> AMLC bl2_boot")
                try:
                    bl2_boot(d, fip)
                except Exception as e:  # noqa: BLE001
                    log.warning("bl2_boot failed: %s -> WR_LARGE_MEM fallback",
                                e)
                    try:
                        d = romboot(d, fw_dir)
                    except Exception as e2:  # noqa: BLE001
                        log.warning("romboot exception: %s", e2)
                        d = None
                if d is not None:
                    d, r2 = wait_device(60)
                    log.info("post-bl2 IDENTIFY: %s",
                             r2.hex(" ") if r2 else None)
            elif vs == "2-4-0-0":
                d = romboot(d, fw_dir)
            # other versions: assume a full u-boot is already there
        except WedgeError as e:
            log.error("%s", e)
            return EXIT_USB_ERROR

        if d is None:
            log.warning("romboot failed; retrying on the next window")
            time.sleep(2)
            continue
        if identify(d) is None:
            log.warning("no usable device for flash; retry")
            continue

        try:
            tpl_cmd(d, "version", 1)
            time.sleep(0.3)
            log.info("tpl version stat: %r", tpl_stat(d))
            flash(d, fw_dir)
            log.info("=== CHASE SUCCESS ===")
            return EXIT_OK
        except SystemExit:
            raise
        except Exception as e:  # noqa: BLE001
            log.error("flash error: %s", e)
            time.sleep(2)

    log.warning("=== chase ended without success ===")
    return EXIT_NO_DEVICE


# ---------------------------------------------------------------------------
# powercycle
# ---------------------------------------------------------------------------

def powercycle(hub: str, port: int, off: float,
               dry_run: bool = False) -> int:
    """Toggle USB port power (uhubctl), with a sysfs fallback.

    Works only when the box is powered from USB. If the box has its own 5 V
    jack, uhubctl does not cut the SoC and a physical unplug is required.
    """
    if dry_run:
        log.info("[dry-run] uhubctl -l %s -p %d -a off ; sleep %g ; -a on",
                 hub, port, off)
        return EXIT_OK

    script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "powercycle.sh")
    if shutil.which("uhubctl"):
        log.info("powercycle: uhubctl -l %s -p %d (%g s off)", hub, port, off)
        subprocess.call(["uhubctl", "-l", hub, "-p", str(port), "-a", "off"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(off)
        subprocess.call(["uhubctl", "-l", hub, "-p", str(port), "-a", "on"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return EXIT_OK

    if os.path.isfile(script):
        log.info("powercycle: falling back to %s (%g s off)", script, off)
        return subprocess.call(["/bin/sh", script, str(off)])

    log.error("uhubctl not found and no powercycle.sh next to this script.\n"
              "  Install uhubctl, or power-cycle the box physically.")
    return EXIT_USAGE


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _fw_files(args) -> Tuple[str, str]:
    return args.fw_dir, args.fip


def cmd_identify(args) -> int:
    if args.dry_run:
        log.info("[dry-run] IDENTIFY_HOST (0x20)")
        return EXIT_OK
    d = find_device()
    if d is None:
        log.info("no Amlogic WorldCup device (%04x:%04x) found", VID, PID)
        return EXIT_NO_DEVICE
    _claim(d)
    r = identify(d)
    if r is None:
        log.info("device present but IDENTIFY failed (wedged?)")
        return EXIT_NO_DEVICE
    log.info("IDENTIFY: %s (%s)", r.hex(" "), version_str(r))
    return EXIT_OK


def cmd_bl2_boot(args) -> int:
    fw_dir, fip = _fw_files(args)
    if args.dry_run:
        log.info("[dry-run] AMLC bl2_boot from %s", fip)
        return EXIT_OK
    if not os.path.isfile(fip):
        log.error("missing FIP file: %s (0.DDR.USB + 1.UBOOT.USB)", fip)
        return EXIT_USAGE
    d = open_device()
    if d is None:
        log.info("no device")
        return EXIT_NO_DEVICE
    r = identify(d)
    log.info("IDENTIFY: %s (%s)", r.hex(" ") if r else None, version_str(r))
    try:
        bl2_boot(d, fip)
        log.info("bl2_boot returned (BL2 END)")
        return EXIT_OK
    except WedgeError as e:
        log.error("%s", e)
        return EXIT_USB_ERROR
    except usb.core.USBError as e:
        wedge_guard(e)
        return EXIT_USB_ERROR


def cmd_romboot(args) -> int:
    fw_dir, _ = _fw_files(args)
    if args.dry_run:
        romboot(None, fw_dir, dry_run=True)
        return EXIT_OK
    d = open_device()
    if d is None:
        log.info("no device")
        return EXIT_NO_DEVICE
    r = identify(d)
    log.info("pre-IDENTIFY: %s (%s)", r.hex(" ") if r else None,
             version_str(r))
    try:
        d = romboot(d, fw_dir)
    except WedgeError as e:
        log.error("%s", e)
        return EXIT_USB_ERROR
    except usb.core.USBError as e:
        wedge_guard(e)
        return EXIT_USB_ERROR
    if d is None:
        time.sleep(3)
        d = open_device()
    return EXIT_OK if d is not None else EXIT_NO_DEVICE


def cmd_flash(args) -> int:
    fw_dir, _ = _fw_files(args)
    if args.dry_run:
        flash(None, fw_dir, dry_run=True)
        return EXIT_OK
    d = open_device()
    if d is None:
        log.info("no device")
        return EXIT_NO_DEVICE
    try:
        flash(d, fw_dir)
    except WedgeError as e:
        log.error("%s", e)
        return EXIT_USB_ERROR
    except usb.core.USBError as e:
        wedge_guard(e)
        return EXIT_USB_ERROR
    return EXIT_OK


def cmd_chase(args) -> int:
    fw_dir, fip = _fw_files(args)
    return chase(args.minutes, fw_dir, fip, dry_run=args.dry_run)


def cmd_powercycle(args) -> int:
    return powercycle(args.hub, args.port, args.off, dry_run=args.dry_run)


def cmd_tplcmd(args) -> int:
    if args.dry_run:
        log.info("[dry-run] TPL_CMD %r (index=%d)", args.text, args.index)
        return EXIT_OK
    d = open_device()
    if d is None:
        log.info("no device")
        return EXIT_NO_DEVICE
    log.info("IDENTIFY: %s", version_str(identify(d)))
    try:
        tpl_cmd(d, args.text, args.index)
        time.sleep(0.2)
        log.info("status: %r", tpl_stat(d, args.statlen))
    except usb.core.USBError as e:
        wedge_guard(e)
    return EXIT_OK


def cmd_bulkcmd(args) -> int:
    if args.dry_run:
        log.info("[dry-run] BULK_CMD %r (index=%d)", args.text, args.index)
        return EXIT_OK
    d = open_device()
    if d is None:
        log.info("no device")
        return EXIT_NO_DEVICE
    log.info("IDENTIFY: %s", version_str(identify(d)))
    try:
        log.info("reply: %r", bulk_cmd(d, args.text, args.index))
    except usb.core.USBError as e:
        wedge_guard(e)
    return EXIT_OK


def cmd_mread(args) -> int:
    if args.dry_run:
        log.info("[dry-run] UPLOAD media=%s name=%s fmt=%s size=%s -> %s",
                 args.media, args.name, args.fmt, args.size, args.out)
        return EXIT_OK
    d = open_device()
    if d is None:
        log.info("no device")
        return EXIT_NO_DEVICE
    size = int(args.size, 0)
    log.info("IDENTIFY: %s", version_str(identify(d)))
    try:
        log.info("upload cmd status: %r",
                 send_cmd(d, "upload %s %s %s 0x%x"
                          % (args.media, args.name, args.fmt, size), "tpl"))
        media_read(d, 0, size, args.out)
    except usb.core.USBError as e:
        wedge_guard(e)
    return EXIT_OK


def cmd_mwrite(args) -> int:
    if args.dry_run:
        log.info("[dry-run] DOWNLOAD media=%s name=%s fmt=%s file=%s",
                 args.media, args.name, args.fmt, args.file)
        return EXIT_OK
    d = open_device()
    if d is None:
        log.info("no device")
        return EXIT_NO_DEVICE
    log.info("IDENTIFY: %s", version_str(identify(d)))
    with open(args.file, "rb") as fh:
        data = fh.read()
    try:
        log.info("download cmd status: %r",
                 send_cmd(d, "download %s %s %s 0x%x"
                          % (args.media, args.name, args.fmt, len(data)), "tpl"))
        log.info("wrote %d bytes", media_write(d, data))
        log.info("get_status: %r",
                 send_cmd(d, "download get_status", "tpl"))
    except usb.core.USBError as e:
        wedge_guard(e)
    return EXIT_OK


def _add_common_options(p: argparse.ArgumentParser, suppress: bool = False) -> None:
    """Add the global options. `suppress` is used on subparsers so that a value
    given after the subcommand overrides, but does not wipe, the one given
    before it. See build_parser()."""
    d: dict = {"default": argparse.SUPPRESS} if suppress else {}
    p.add_argument("--fw-dir", help="unpacked firmware dir", **d)
    p.add_argument("--fip", help="u-boot FIP blob (0.DDR.USB + 1.UBOOT.USB)",
                   **d)
    p.add_argument("--timeout", type=int, help="control timeout in ms", **d)
    p.add_argument("-v", "--verbose", action="store_true",
                   help="debug logging", **d)
    p.add_argument("--log-file", help="also append logs to this file", **d)
    p.add_argument("--dry-run", action="store_true",
                   help="show the steps without touching the device", **d)
    p.add_argument("--no-reset", action="store_true",
                   help="do not USB-reset before opening the device", **d)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="x96flash.py",
        description="Amlogic WorldCup USB romboot + flasher (S905W/S905X).",
        epilog="See docs/PROTOCOL.md, docs/GOTCHAS.md and docs/TROUBLESHOOTING.md.",
    )
    _add_common_options(ap)
    ap.set_defaults(fw_dir=DEFAULT_FW_DIR, fip=DEFAULT_FIP, timeout=2500,
                    verbose=False, log_file=None, dry_run=False, no_reset=False)

    sub = ap.add_subparsers(dest="cmd")

    def add(name, **kw):
        p = sub.add_parser(name, **kw)
        _add_common_options(p, suppress=True)
        return p

    add("identify", help="IDENTIFY_HOST and print the version"
        ).set_defaults(func=cmd_identify)

    add("bl2-boot", aliases=["bl2boot"],
        help="AMLC romboot handshake (BootROM only)"
        ).set_defaults(func=cmd_bl2_boot)

    add("romboot", help="load DDR+u-boot into RAM and run them"
        ).set_defaults(func=cmd_romboot)

    add("flash", help="flash partitions (full u-boot must be up)"
        ).set_defaults(func=cmd_flash)

    p = add("chase", help="wait for the box, romboot, then flash")
    p.add_argument("minutes", nargs="?", type=float, default=60.0)
    p.set_defaults(func=cmd_chase)

    p = add("powercycle", help="toggle USB port power (uhubctl)")
    p.add_argument("--hub", default=DEFAULT_HUB)
    p.add_argument("--port", type=int, default=DEFAULT_HUB_PORT)
    p.add_argument("--off", type=float, default=2.0,
                   help="seconds to keep the port off (default: 2)")
    p.set_defaults(func=cmd_powercycle)

    p = add("tplcmd", help="send a TPL_CMD and print the status")
    p.add_argument("text")
    p.add_argument("--index", type=int, default=1)
    p.add_argument("--statlen", type=int, default=64)
    p.set_defaults(func=cmd_tplcmd)

    p = add("bulkcmd", help="send a BULK_CMD and print the reply")
    p.add_argument("text")
    p.add_argument("--index", type=int, default=2)
    p.set_defaults(func=cmd_bulkcmd)

    p = add("mread", help="read a media/partition over UPLOAD")
    p.add_argument("media", choices=["store", "mem"])
    p.add_argument("name")
    p.add_argument("fmt", nargs="?", default="normal")
    p.add_argument("size")
    p.add_argument("out")
    p.set_defaults(func=cmd_mread)

    p = add("mwrite", help="write a file over DOWNLOAD")
    p.add_argument("media", choices=["store", "mem"])
    p.add_argument("name")
    p.add_argument("fmt", nargs="?", default="normal")
    p.add_argument("file")
    p.set_defaults(func=cmd_mwrite)

    return ap


def main(argv=None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)

    setup_logging(args.verbose, args.log_file)
    _RUNTIME_OPTS["timeout"] = args.timeout
    _RUNTIME_OPTS["do_reset"] = not args.no_reset

    if not getattr(args, "func", None):
        ap.print_help()
        return EXIT_USAGE

    # --dry-run must work without pyusb; other commands need it.
    if usb is None and not args.dry_run:
        log.error("%s", PYUSB_HINT)
        return EXIT_USAGE

    if args.dry_run:
        try:
            return args.func(args)
        except KeyboardInterrupt:
            return 130

    try:
        return args.func(args)
    except KeyboardInterrupt:
        log.warning("interrupted")
        return 130
    except WedgeError as e:
        log.error("%s", e)
        return EXIT_USB_ERROR
    except BackendError as e:
        log.error("%s", e)
        return EXIT_USAGE
    except SystemExit as e:
        return int(e.code) if isinstance(e.code, int) else EXIT_USAGE
    except usb.core.USBError as e:
        try:
            wedge_guard(e)
        except WedgeError as w:
            log.error("%s", w)
            return EXIT_USB_ERROR
        log.error("USB error: %s", e)
        return EXIT_USB_ERROR


if __name__ == "__main__":
    sys.exit(main())
