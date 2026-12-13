# PR 18 validation — 2026-12-13

Target: `Schnuartz/specter-diy#18`, reviewed with the follow-up fixes from
`schnuartz-ai/specter-diy#16` (`f6ad0479bf6776b560b79e48bcd8c28e6135a6fd`).

Pinned dependencies:

- f469-disco: `9877c2132e814b871315bad632af2eb0c123893e`
- MicroPython: `2b9abb309c7fc77bad5722bc649ba2aa146684b3`
- embit: `eb6104fd85d3becabba628756cd5e1b75619f3a1`
- bootloader: `b97192322c32f3fc54a93c2049b800e9c21f27c0`

Confirmed results:

- Native Specter suite: 111 tests, no failures or skips (Linux GCC available),
  including the three new simulator-driver regression tests.
- Python source compilation: passed.
- embit with the locally compiled pinned secp256k1-zkp backend: 112 tests passed.
- Explicit Liquid/PSET suite: 9 tests passed, no skips.
- Recursive submodule checkout matches all recorded pins.
- Board CI for f469-disco `9877c213`: successful run 49106539237.
- Hardware identified: STM32F469I-DISCOVERY, 2 MiB internal flash, ST-Link V2J40M27.
- Readout protection level 0; all internal flash write-protection bits inactive.
- Full original internal flash backed up privately as `original-flash.bin`.
  SHA256: `1ef4216ce04b76183c3f5f5e69ecd7ecfb9f23c907cfc253ae32607a2e8ceaee`.

Hardware authorization: user confirmed this is a disposable test device and
explicitly permitted firmware flashing and irreversible deletion of test data.
The backup may contain wallet data and must never be published or committed.

Known release blockers remain: wipe-marker conflict with the secure bootloader's
protected/signed firmware range, and lack of physical keystore isolation in the
experimental defective-QSPI fallback. Unit tests do not resolve these design
issues or prove tolerance to real brownouts. The attached board currently has
legacy firmware bytes in the future wipe-record sector at `0x08180000`; upgrading
must account for that pre-existing sector content.

Additional completed checks:

- Unix simulator build and frozen-import smoke test: passed.
- MicroPython application suite: 36 tests passed.
- Bitcoin Core v27.1 regtest end-to-end signing suite: 16 tests passed in 49.913 s.
  The isolated node used `-deprecatedrpc=create_bdb` for the legacy miniscript
  test wallet. No existing Bitcoin Core node or user wallet was touched.
- Normal-QSPI firmware compiled twice, with a clean STM32 build in between;
  binaries are byte-identical (SHA256
  `88ae23c623a8c261b9ca7ad280b670b342dedd07cd55c4a423e22c737ba868df`).
  This verifies reproducibility with the locally installed GCC ARM 13.2 toolchain;
  it does not claim equality with the Docker release toolchain (GCC ARM 9).
- Defective-QSPI firmware: build passed.
- Normal-QSPI firmware on the attached board: programmed and verified, but stops
  in `specter_storage_halt` before application startup. The board cannot currently
  validate a working normal-QSPI storage path.
- Fallback test firmware: flashed and verified; display init, first/last SDRAM
  blocks, negative/out-of-range block rejection, ECDSA and Schnorr verification,
  and 300 display update calls passed on the MCU.
- Persistent fallback test file survived hardware reset: counter advanced 1 -> 2.
  Full test completion reported `PR18_TEST_PASS`; final free heap 239344 bytes.

Test-driver fixes made locally:

- Retry connection until simulator readiness, with a bounded deadline.
- Enforce receive timeouts and detect EOF rather than hanging indefinitely.
- Send simulator logs to a temporary file; the previous unconsumed stdout pipe
  filled and blocked the signing simulator during the complete integration suite.
- Three regression checks cover delayed startup, silent peers and disconnects.

Build environment notes: Windows checked out Git symlinks as plain files; the
Linux source copy restored all 110 recorded symlinks before compiling. Switching
frozen manifests in an existing build cached the previous `boot.mpy`; refreshing
the test boot source corrected the test image. Hardware logging starts at
115200 baud and changes to 9600 when `platform` initializes its ST-Link UART.

Factory reset on the fallback board: passed. Test sentinel files were written to
`/flash/keystore` and `/flash/qspi`, flushed, and erased through the actual
`pyb.specter_wipe()` path. After reboot, `specter_take_completed_wipe()` returned
true, both sentinels and the keystore directory were absent, the new self-test
counter was 1, and direct SWD readback confirmed `FFFFFFFF FFFFFFFF` in the marker.

Torn-marker hardware fault injection: both `FFFFFFFE` and `00000001` programmed
into the fallback policy slot at `0x08180004` were recovered correctly after
reset. For each value, the firmware erased a previously flushed sentinel,
reported completed recovery, passed its board self-test and fully erased the
marker again. These tests inject durable partial-record states; they do not
emulate an analog voltage ramp or a power cut during a physical sector erase.

Cold-start recovery: a fresh sentinel was flushed and a pending wipe record
(`FFFFFFFF 00000000`) was programmed and read back. The MCU was left halted
BEFORE recovery. The user then removed all board power and reconnected it.
After resolving a USB enumeration error by reconnecting again, SWD readback
showed `FFFFFFFF FFFFFFFF`, the cold-start sentinel was absent, and the board
reported `PR18_TEST_PASS`. The persistent self-test counter was 2, consistent
with the additional reconnect; the one-shot recovery flag was already false on
this subsequent boot. This demonstrates completed recovery across the physical
power cycle, without claiming an interruption during a sector erase.

Display update calls and MCU memory checks do not prove the user's visible
display or touch-confirmation timing. Secure-bootloader operation, a working
normal-QSPI board, and timed brownouts during actual flash erase/program remain
outside the hardware evidence collected here.

Additional existing status-reporting caveat: `boot/main/boot.py` hardcodes
`platform.bootloader_locked = True`, including for the unsigned no-bootloader
image used here. That field is not evidence of secure boot. SWD option-byte
readback showed no active protection on this test board; its firmware boot-mode
and flash-protection fields must be considered separately. This should be
corrected before presenting an unsigned image as a protected wallet firmware.

Final board state: the test sentinel was removed and the normal-interface,
unsigned defective-QSPI firmware was programmed with readback verification and
hardware reset. Image `fallback-main.hex` SHA256:
`912c197a534306e8a690287ee027d771c02d182e7a697ec86563916a058a2975`.
The main firmware contains the reviewed application code rather than the
automated board-check boot script. The user confirmed that the normal interface
and touchscreen work, with no reported visible flicker or error message.
No firmware signing, GitHub posting or merge was performed.
