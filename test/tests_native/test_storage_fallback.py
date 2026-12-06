import builtins
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import platform
from apps.wallets.wallet import WalletError
from apps.wallets.manager import WalletManager
from tests.util import clear_testdir, get_keystore, get_wallets_app, show_loader, communicate


class StorageFallbackTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("bash"), "bash required")
    def test_release_builds_default_to_qspi_and_isolate_opt_in(self):
        script = Path(__file__).resolve().parents[2] / "build_firmware.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = root / "make"
            fake.write_text("#!/bin/sh\nmkdir -p bin\nprintf '%s\\n' \"$*\" >> make.log\ntouch bin/specter-diy.bin bin/specter-diy.hex\n")
            fake.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ.get("PATH", ""))
            env.pop("F469_DISABLE_QSPI", None)
            subprocess.run(["bash", str(script), "nobootloader"], cwd=tmp, env=env, check=True, stdout=subprocess.PIPE)
            self.assertIn("F469_DISABLE_QSPI=0", (root / "make.log").read_text())
            self.assertTrue((root / "release/disco-nobootloader.bin").exists())
            env["F469_DISABLE_QSPI"] = "1"
            subprocess.run(["bash", str(script), "nobootloader"], cwd=tmp, env=env, check=True, stdout=subprocess.PIPE)
            self.assertIn("F469_DISABLE_QSPI=1", (root / "make.log").read_text())
            self.assertTrue((root / "release/defective-qspi/disco-nobootloader.bin").exists())

    def test_only_explicit_disabled_build_redirects_qspi(self):
        with patch.object(platform, "simulator", False), \
             patch.object(platform.pyb, "f469_qspi_disabled", 1, create=True), \
             patch.object(platform.os, "stat", side_effect=OSError(19)):
            self.assertTrue(platform.fpath("/qspi/wallets").endswith("/flash/qspi/wallets"))

        with patch.object(platform, "simulator", False), \
             patch.object(platform.pyb, "f469_qspi_disabled", 0, create=True), \
             patch.object(platform.os, "stat", side_effect=OSError(19)):
            with self.assertRaises(OSError):
                platform.fpath("/qspi/wallets")

    def test_strict_path_existence_only_treats_enoent_as_absent(self):
        with patch.object(platform.os, "stat", return_value=()):
            self.assertTrue(platform.path_exists_strict("test"))
        with patch.object(platform.os, "stat", side_effect=OSError(2)):
            self.assertFalse(platform.path_exists_strict("test"))
        for err in (OSError(5), OSError(13), OSError()):
            with patch.object(platform.os, "stat", side_effect=err):
                with self.assertRaises(OSError):
                    platform.path_exists_strict("test")

    def test_platform_sync_skips_simulator_and_propagates_hardware_errors(self):
        with patch.object(platform, "simulator", True), \
             patch.object(platform.os, "sync") as os_sync:
            platform.sync()
            os_sync.assert_not_called()

        with patch.object(platform, "simulator", False), \
             patch.object(platform.os, "sync", side_effect=OSError(5)):
            with self.assertRaises(OSError):
                platform.sync()

    def test_reserve_accounts_for_allocation_and_fails_closed(self):
        with patch.object(platform, "simulator", False), \
             patch.object(platform.os, "statvfs", return_value=(512, 512, 100, 34, 34, 0, 0, 0, 0, 0)):
            # 16 KiB reserve plus three 512-byte blocks cannot fit.
            with self.assertRaises(OSError):
                platform.ensure_qspi_space(1)
        with patch.object(platform, "simulator", False), \
             patch.object(platform.os, "statvfs", side_effect=OSError(5)):
            with self.assertRaises(OSError):
                platform.ensure_qspi_space(1)

    def test_flash_wipe_requires_flushed_persistent_readback(self):
        class FakeFlash:
            instance = None

            def __init__(self):
                self.pending = {}
                self.persisted = {}
                self.raw_reads = 0
                self.flush_ranges = []
                self.readback_buffers = set()
                FakeFlash.instance = self

            def ioctl(self, command, _arg):
                if command == 4:
                    return block_count
                if command == 5:
                    return 512
                if command == 3:
                    if failure == "flush" or (failure == "final_flush" and not self.pending):
                        return -5
                    if self.pending:
                        self.flush_ranges.append((min(self.pending), max(self.pending) + 1))
                    self.persisted.update(self.pending)
                    self.pending.clear()
                    return 0
                return 0

            def writeblocks(self, block, data):
                if failure == "write":
                    return -5
                for offset in range(0, len(data), 512):
                    self.pending[block + offset // 512] = bytes(data[offset:offset + 512])
                return 0

            def readblocks(self, _block, _data):
                raise AssertionError("wipe verification must bypass the writeback cache")

            def readblocks_persistent(self, block, data):
                self.raw_reads += 1
                self.readback_buffers.add(id(data))
                if failure == "read" or (failure == "qspi_read" and block >= 448):
                    return -5
                for offset in range(0, len(data), 512):
                    index = block + offset // 512
                    if index in self.pending or index not in self.persisted:
                        raise AssertionError("readback preceded a successful flush")
                    data[offset:offset + 512] = self.persisted[index]
                if ((failure == "mismatch" and self.raw_reads == 1) or
                        (failure == "qspi_mismatch" and block >= 448)):
                    data[0] ^= 1
                return 0

        for qspi_disabled in (0, 1):
            # A small synthetic QSPI range also exercises a short last chunk.
            block_count = 448 if qspi_disabled else 467
            failures = ("success", "write", "flush", "final_flush", "read", "mismatch")
            if not qspi_disabled:
                failures += ("qspi_read", "qspi_mismatch")
            for failure in failures:
                with self.subTest(qspi_disabled=qspi_disabled, failure=failure):
                    FakeFlash.instance = None
                    with patch.object(platform, "simulator", False), \
                         patch.object(platform, "delete_recursively"), \
                         patch.object(platform.os, "umount", create=True), \
                         patch.object(platform.pyb, "Flash", FakeFlash, create=True), \
                         patch.object(platform.pyb, "f469_qspi_disabled", qspi_disabled, create=True), \
                         patch.object(platform, "reboot") as reboot:
                        if failure == "success":
                            platform.wipe()
                            reboot.assert_called_once()
                            flash = FakeFlash.instance
                            self.assertEqual(set(flash.persisted), set(range(256, block_count)))
                            self.assertEqual(flash.raw_reads, (block_count - 256 + 7) // 8)
                            expected = [(256, 288), (288, 320), (320, 448)]
                            if not qspi_disabled:
                                expected += [(448, 456), (456, 464), (464, 467)]
                            self.assertEqual(flash.flush_ranges, expected)
                            self.assertEqual(len(flash.readback_buffers), 1 if qspi_disabled else 2)
                        else:
                            with self.assertRaises(OSError):
                                platform.wipe()
                            reboot.assert_not_called()
                            if failure in ("write", "flush"):
                                self.assertEqual(FakeFlash.instance.raw_reads, 0)
                            if failure == "read":
                                self.assertEqual(FakeFlash.instance.raw_reads, 1)
                            if failure == "final_flush":
                                self.assertEqual(set(FakeFlash.instance.persisted),
                                                 set(range(256, block_count)))

    def test_corrupt_wallet_does_not_block_or_get_deleted_with_healthy_wallet(self):
        clear_testdir()
        try:
            ks = get_keystore()
            manager = get_wallets_app(ks, "regtest").manager
            default_descriptor = manager.path + "/0/descriptor"
            with open(default_descriptor, "rb") as f:
                original = f.read()
            partial = manager.path + "/1"
            os.mkdir(partial)
            with open(partial + "/descriptor", "wb") as f:
                f.write(b"interrupted write")
            loaded = manager.load_wallets()
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].path, manager.path + "/0")
            self.assertEqual(len(manager.wallet_load_errors), 1)
            self.assertTrue(os.path.exists(partial + "/descriptor"))
            with open(default_descriptor, "rb") as f:
                self.assertEqual(f.read(), original)
        finally:
            clear_testdir()

    def test_wallet_load_diagnostics_are_bounded(self):
        clear_testdir()
        try:
            manager = get_wallets_app(get_keystore(), "regtest").manager
            for wid in range(1, 8):
                os.mkdir(manager.path + "/%d" % wid)
            loaded = manager.load_wallets()
            self.assertEqual(len(loaded), 1)
            self.assertEqual(manager.wallet_load_error_count, 7)
            self.assertEqual(len(manager.wallet_load_errors), 3)
            self.assertTrue(os.path.exists(manager.path + "/7"))
            manager.load_wallets()
            self.assertEqual(manager.wallet_load_error_count, 7)
        finally:
            clear_testdir()

    def test_new_wallet_id_includes_unreadable_wallet_directories(self):
        clear_testdir()
        try:
            manager = get_wallets_app(get_keystore(), "regtest").manager
            os.mkdir(manager.path + "/9")
            os.mkdir(manager.path + "/2")
            with open(manager.path + "/99", "wb") as f:
                f.write(b"not a wallet directory")
            wallet = manager.WalletClass.parse(
                "Test&" + str(manager.wallets[0].descriptor)
            )
            manager.add_wallet(wallet)
            self.assertEqual(wallet.path, manager.path + "/10")
            self.assertTrue(os.path.exists(manager.path + "/9"))
        finally:
            clear_testdir()

    def test_interrupted_transactional_wallet_creation_at_each_persistence_step(self):
        failures = ("mkdir", "descriptor", "meta", "pre_sync", "verify", "rename", "post_sync")
        for failure in failures:
            with self.subTest(failure=failure):
                clear_testdir()
                try:
                    manager = get_wallets_app(get_keystore(), "regtest").manager
                    final_path = manager.path + "/1"
                    stage_path = manager.path + "/.pending-wallet-1"
                    descriptor = str(manager.wallets[0].descriptor)
                    wallet = manager.WalletClass.parse("Transaction test&" + descriptor)
                    real_mkdir, real_rename = os.mkdir, os.rename
                    real_platform_sync = platform.sync
                    real_save = manager.keystore.save_aead
                    real_from_path = manager.WalletClass.from_path
                    sync_calls = [0]

                    def injected_mkdir(path, *args, **kwargs):
                        if failure == "mkdir" and path == stage_path:
                            raise OSError(5)
                        return real_mkdir(path, *args, **kwargs)

                    def injected_save(path, *args, **kwargs):
                        if ((failure == "descriptor" and path.endswith("/descriptor")) or
                                (failure == "meta" and path.endswith("/meta"))):
                            raise OSError(5)
                        return real_save(path, *args, **kwargs)

                    def injected_sync():
                        # Inject only at the two transaction barriers. File
                        # writes have their own sync calls inside the keystore.
                        if sys._getframe(1).f_code.co_name == "_save_wallet_transactionally":
                            sync_calls[0] += 1
                            if ((failure == "pre_sync" and sync_calls[0] == 1) or
                                    (failure == "post_sync" and sync_calls[0] == 2)):
                                raise OSError(5)
                        return real_platform_sync()

                    def injected_from_path(path, keystore):
                        if failure == "verify" and path == stage_path:
                            raise WalletError("injected verification failure")
                        return real_from_path(path, keystore)

                    def injected_rename(source, target):
                        if failure == "rename" and source == stage_path:
                            raise OSError(5)
                        return real_rename(source, target)

                    with patch.object(os, "mkdir", side_effect=injected_mkdir), \
                         patch.object(os, "rename", side_effect=injected_rename), \
                         patch.object(platform, "sync", injected_sync), \
                         patch.object(platform, "simulator", False), \
                         patch.object(manager.keystore, "save_aead", side_effect=injected_save), \
                         patch.object(manager.WalletClass, "from_path", side_effect=injected_from_path):
                        with self.assertRaises((OSError, WalletError), msg=failure):
                            manager.add_wallet(wallet)
                    if failure == "post_sync":
                        self.assertTrue(os.path.exists(final_path))
                        self.assertFalse(os.path.exists(stage_path))
                        loaded = manager.load_wallets()
                        self.assertEqual(len(loaded), 2)
                    else:
                        self.assertFalse(os.path.exists(final_path))
                        self.assertFalse(os.path.exists(stage_path))
                        self.assertEqual(len(manager.wallets), 1)
                    self.assertTrue(os.path.exists(manager.path + "/0/descriptor"))
                finally:
                    clear_testdir()

    def test_abandoned_wallet_staging_directory_is_recovered_without_touching_wallets(self):
        clear_testdir()
        try:
            manager = get_wallets_app(get_keystore(), "regtest").manager
            pending = manager.path + "/.pending-wallet-4"
            os.mkdir(pending)
            with open(pending + "/descriptor", "wb") as f:
                f.write(b"interrupted transaction")
            loaded = manager.load_wallets()
            self.assertEqual(len(loaded), 1)
            self.assertFalse(os.path.exists(pending))
            self.assertTrue(os.path.exists(manager.path + "/0/descriptor"))
        finally:
            clear_testdir()

    def test_failed_new_wallet_is_not_registered_or_left_partial(self):
        clear_testdir()
        try:
            manager = get_wallets_app(get_keystore(), "regtest").manager
            class BrokenWallet:
                def save(self, keystore, path):
                    with open(path + "/descriptor", "wb") as f:
                        f.write(b"partial")
                    raise OSError(28)
            wallet = BrokenWallet()
            with self.assertRaises(OSError):
                manager.add_wallet(wallet)
            self.assertNotIn(wallet, manager.wallets)
            self.assertFalse(os.path.exists(manager.path + "/1"))
            self.assertTrue(os.path.exists(manager.path + "/0/descriptor"))
        finally:
            clear_testdir()

    def test_failed_default_creation_removes_only_new_directory(self):
        clear_testdir()
        try:
            ks = get_keystore()
            manager = WalletManager("testdir/newwallets")
            def fail_creation(path):
                with open(path + "/descriptor", "wb") as f:
                    f.write(b"partial")
                raise OSError(28)
            with patch.object(manager, "create_default_wallet", side_effect=fail_creation):
                with self.assertRaises(OSError):
                    manager.init(ks, "regtest", show_loader, communicate)
            self.assertFalse(os.path.exists(manager.path + "/0"))
        finally:
            clear_testdir()

    def test_interrupted_fallback_replacement_preserves_old_authenticated_data(self):
        clear_testdir()
        try:
            ks = get_keystore()
            path = "testdir/encrypted"
            with patch.object(platform, "is_qspi_path", return_value=True), \
                 patch.object(platform, "ensure_qspi_space"):
                ks.save_aead(path, plaintext=b"old")
                real_rename = os.rename
                def fail_install(src, dst):
                    if src == path + ".tmp":
                        raise OSError(28)
                    return real_rename(src, dst)
                with patch.object(os, "rename", side_effect=fail_install):
                    with self.assertRaises(OSError):
                        ks.save_aead(path, plaintext=b"new")
                self.assertEqual(ks.load_aead(path)[1], b"old")
                ks.save_aead(path, plaintext=b"new")
                self.assertEqual(ks.load_aead(path)[1], b"new")
                self.assertFalse(os.path.exists(path + ".bak"))
        finally:
            clear_testdir()

    def test_interruption_at_each_fallback_replacement_step(self):
        clear_testdir()
        try:
            ks = get_keystore()
            real_rename, real_remove = os.rename, os.remove
            for failure in ("sync1", "sync2", "sync3", "sync4", "backup", "install", "remove"):
                path = "testdir/step_" + failure
                with patch.object(platform, "is_qspi_path", return_value=True), \
                     patch.object(platform, "ensure_qspi_space"):
                    ks.save_aead(path, plaintext=b"old")
                    calls = [0]
                    def injected_sync():
                        calls[0] += 1
                        if failure == "sync%d" % calls[0]:
                            raise OSError(5)
                    def injected_rename(src, dst):
                        if (failure == "backup" and src == path) or (failure == "install" and src == path + ".tmp"):
                            raise OSError(5)
                        # MicroPython FAT unlinks an existing destination before
                        # rename; both destinations must always be absent.
                        self.assertFalse(os.path.exists(dst))
                        return real_rename(src, dst)
                    def injected_remove(target):
                        if failure == "remove" and target == path + ".bak":
                            raise OSError(5)
                        return real_remove(target)
                    with patch.object(ks, "_fallback_sync", side_effect=injected_sync), \
                         patch.object(os, "rename", side_effect=injected_rename), \
                         patch.object(os, "remove", side_effect=injected_remove):
                        with self.assertRaises(OSError, msg=failure):
                            ks.save_aead(path, plaintext=b"new")
                    self.assertIn(ks.load_aead(path)[1], (b"old", b"new"), failure)
        finally:
            clear_testdir()

    def test_corrupt_fallback_target_does_not_hide_integrity_failure(self):
        clear_testdir()
        try:
            ks = get_keystore()
            path = "testdir/encrypted"
            with patch.object(platform, "is_qspi_path", return_value=True), \
                 patch.object(platform, "ensure_qspi_space"):
                ks.save_aead(path, plaintext=b"old")
                os.rename(path, path + ".bak")
                with open(path, "wb") as f:
                    f.write(b"tampered")
                with self.assertRaises(Exception):
                    ks.load_aead(path)
                with self.assertRaises(Exception):
                    ks.save_aead(path, plaintext=b"new")
                self.assertTrue(os.path.exists(path + ".bak"))
                os.remove(path)
                self.assertEqual(ks.load_aead(path)[1], b"old")
                with open(path + ".bak", "wb") as f:
                    f.write(b"tampered backup")
                with self.assertRaises(Exception):
                    ks.load_aead(path)
        finally:
            clear_testdir()

    def test_short_write_and_close_failure_do_not_truncate_old_file(self):
        clear_testdir()
        try:
            ks = get_keystore()
            real_open = builtins.open
            for mode in ("short", "close"):
                path = "testdir/failed_" + mode
                with patch.object(platform, "is_qspi_path", return_value=True), \
                     patch.object(platform, "ensure_qspi_space"):
                    ks.save_aead(path, plaintext=b"old")
                    class FaultyFile:
                        def __init__(self):
                            self.file = real_open(path + ".tmp", "wb")
                        def __enter__(self):
                            return self
                        def __exit__(self, *args):
                            self.file.close()
                            if mode == "close":
                                raise OSError(5)
                        def write(self, data):
                            if mode == "short":
                                return self.file.write(data[:1])
                            return self.file.write(data)
                    def injected_open(name, *args, **kwargs):
                        if name == path + ".tmp" and args and args[0] == "wb":
                            return FaultyFile()
                        return real_open(name, *args, **kwargs)
                    with patch.object(builtins, "open", side_effect=injected_open):
                        with self.assertRaises(OSError):
                            ks.save_aead(path, plaintext=b"new")
                    self.assertEqual(ks.load_aead(path)[1], b"old")
        finally:
            clear_testdir()
