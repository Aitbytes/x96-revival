# Evidence logs

Sanitized excerpts of the logs produced during the recovery night
(2026-12-08). They are kept as evidence for the claims in `docs/GOTCHAS.md` and
`docs/TROUBLESHOOTING.md`. No credentials, private IPs or hostnames remain.

| File | What it shows |
|------|----------------|
| `x96flash.log` | a `chase` run: SPL detected, DDR written, u-boot write stalled |
| `fip_flash.log` | the `romboot`/flash sequence and the `RUN`/write failures |
| `fip_sram.log` | the "FIP in SRAM" attempt ending in `[Errno 16] Resource busy` |
| `flashfull.log` | an early `flash` attempt at the SPL: no media channel, empty acks |
| `manual_rom.log` / `.out` | manual power-cycle with the toothpick: only SPL `2-4-0-0` reached |
| `identrace.out` | `usb_reset` hitting a device that is no longer enumerated |
| `watch_recover.log` | passive recovery watcher - the box stayed `absent` |
| `resume.log` | a later watcher run, still `absent` |
| `romboot.log` / `romboot2.log` | step-by-step `romboot` milestones |
| `seq.log` | the `WR_LARGE_MEM` one-shot write of the FIP (753664 B) |
| `boxwatch.log` | the `bw.service` watcher on the host, logging the box state |
| `romrace.log.trimmed` | `romrace` chasing the BootROM window (head/interesting/tail) |
| `quiet.log` | `no device` at the very start of the session |

`romrace.log` is the only log trimmed (it is a long poll loop); the file kept
in the repo is `romrace.log.trimmed`. At flash time there was no `chase.log`
(the run that would have written it was interrupted by the successful manual
power-cycle route).
