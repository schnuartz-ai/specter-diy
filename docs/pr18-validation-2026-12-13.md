# PR 18 validation — 2026-12-13

Target: `Schnuartz/specter-diy#18`, reviewed with the follow-up fixes from
`schnuartz-ai/specter-diy#16` (`f6ad0479bf6776b560b79e48bcd8c28e6135a6fd`).

Baseline dependency revisions before the follow-up fixes:

- f469-disco: `9877c2132e814b871315bad632af2eb0c123893e`
- MicroPython: `2b9abb309c7fc77bad5722bc649ba2aa146684b3`
- embit: `eb6104fd85d3becabba628756cd5e1b75619f3a1`
- bootloader: `b97192322c32f3fc54a93c2049b800e9c21f27c0`

Follow-up fork revisions used by the fixes:

- f469-disco: `b67c3eb2ed727c23c02bfd715688e70ef7e00fcc`
- MicroPython: `2d24e695bfaf882646fd02f5dd07560081420075`
- bootloader: `adcdec7ce19d09a44cc4ef50ca973007da8a2e9f` (version 1.0.3)
- embit: `eb6104fd85d3becabba628756cd5e1b75619f3a1`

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

The follow-up code branch addresses the two storage-layout blockers: sector 20
is outside the signed/write-protected application range, and the internal-flash
QSPI fallback has been removed. The bootloader is versioned as 1.0.3 so an
existing 1.0.2 installation can accept the updated map. PIN and encrypted data
key changes now share one authenticated transaction.

Hardware and release validation are still incomplete. The board has not run
this updated secure bootloader; the attached board's normal-QSPI firmware
previously halted before application startup. The earlier flash backup noted
legacy bytes in the future marker region. A later completed-wipe readback showed
both marker words erased, but did not validate upgrading from that earlier image
or prove the whole sector blank. Do not treat the older hardware run as evidence
for this branch. Real power loss during sector erase/program, secure-boot and
write-protection operation, display/touch timing under faults, and Liquid proof
and QR animation remain untested.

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

Follow-up status-reporting fixes in the local working tree:

- Removed the hardcoded bootloader lock values from both normal and debug boot.
  The lock status now stays `unknown` because the current firmware has no
  verifiable secure-boot attestation source.
- Corrected F469 write-protection reporting to check the 12 nWRP bits in both
  flash banks. If bank 2's option bytes cannot be read, the status is `unknown`.
- Added five regression cases for unprotected/protected banks, an unreadable
  register, simulator status and the unknown bootloader-lock state. The full
  native suite passed with 116 tests after these changes.

Follow-up fixes implemented and validated in this follow-up branch:

- Reserve sector 20 at `0x08180000` outside the signed firmware range by
  aligning the bootloader memory map and MicroPython linker boundary. The
  firmware range is 1408 KiB from `0x08020000`; firmware and bootloader linked
  successfully, and the unsigned upgrade package assembled with test keys.
- Remove the internal-flash QSPI fallback from build and application routing.
  This avoids sharing erase sectors with the keystore; devices with failed QSPI
  cannot use this firmware until their QSPI storage is repaired.
- Store the PIN hash, retry counter, and PIN-encrypted data key in one
  authenticated transactional record. Existing split PIN files are migrated
  after readback verification. Missing state after initialization fails closed.
- Accept a correct PIN on the tenth attempt while wiping after an incorrect
  tenth attempt.
- Report bootloader-lock status as unknown without attestation and read the
  F469 write-protection state from both flash banks.
- Repair the simulator/Bitcoin Core integration harness so the USB host and
  regtest daemon are started explicitly, with bounded RPC readiness and quiet
  process output.

Code-level validation on this branch:

| Suite | Result |
|---|---:|
| Native Specter tests, including storage fault injection | 119/119 |
| MicroPython application tests and frozen-import smoke test | 36/36 |
| embit tests (Bitcoin, Liquid and PSET unit coverage) | 112/112 |
| Bitcoin Core regtest signing integration | 16/16 |
| f469-disco tests | 29/29 |
| Bootloader unit tests | 28 cases, 91,389 assertions |
| F469 firmware and bootloader link | Passed with installed GCC 13.2 |
| Initial and unsigned 1.0.3 upgrade package assembly | Passed with test keys |

The bootloader build needed `-Wno-error=array-parameter` for the installed GCC
13.2 because the existing SHA2 source has parameter-bound warnings; no source
warning was suppressed in the repository. The exact release Docker build remains
unverified: the container could not download the pinned ARM GCC 9 toolchain
because the local TLS certificate chain rejected the download. The standard
application firmware linked at 1,395,624 bytes of text and 2,560 bytes of data,
within the 1408 KiB signed range.

Hardware results above belong to the earlier fallback firmware image, not this
QSPI-only code branch. Secure-boot operation and write protection were not
verified on the board; its normal-QSPI firmware previously halted before app
startup. The physical board also has not had a controlled power cut during an
actual erase/program operation, and display/touch confirmation timing under
fault conditions and Liquid proof/QR animation remain untested. The linked
artifacts are unsigned and were not flashed.

Final board state: the test sentinel was removed and the normal-interface,
unsigned defective-QSPI firmware was programmed with readback verification and
hardware reset. Image `fallback-main.hex` SHA256:
`912c197a534306e8a690287ee027d771c02d182e7a697ec86563916a058a2975`.
The main firmware contains the reviewed application code rather than the
automated board-check boot script. The user confirmed that the normal interface
and touchscreen work, with no reported visible flicker or error message.
No firmware signing or merge was performed. The validation report was posted
to PR #18 as a comment using the authorized `schnuartz-ai` account.
