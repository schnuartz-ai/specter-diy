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
from keystore.flash import FlashKeyStore
from keystore.core import PinError
from helpers import aead_encrypt, tagged_hash
from apps.wallets.wallet import WalletError
from apps.wallets.manager import WalletManager
from tests.util import clear_testdir, get_keystore, get_wallets_app, show_loader, communicate


class StorageFallbackTest(unittest.TestCase):
    def new_flash_keystore(self, pin="1234"):
        platform.maybe_mkdir("testdir")
        platform.maybe_mkdir("testdir/keystore")
        ks = FlashKeyStore()
        ks.path = "testdir/keystore"
        ks.load_secret(ks.path)
        ks.load_state()
        if pin is not None:
            ks._set_pin(pin)
        return ks

    def reload_flash_keystore(self):
        ks = FlashKeyStore()
        ks.path = "testdir/keystore"
        ks.load_secret(ks.path)
        ks.load_state()
        return ks

    def test_pin_change_commits_pin_and_wrapped_key_as_one_recoverable_state(self):
        for fail_sync in (1, 2, 3, 4):
            with self.subTest(fail_sync=fail_sync):
                clear_testdir()
                try:
                    ks = self.new_flash_keystore()
                    old_enc_secret = ks.enc_secret
                    original_sync = platform.sync
                    sync_calls = [0]

                    def injected_sync():
                        sync_calls[0] += 1
                        if sync_calls[0] == fail_sync:
                            raise OSError(5)
                        return original_sync()

                    with patch.object(platform, "sync", side_effect=injected_sync):
                        with self.assertRaises(OSError):
                            ks._set_pin("5678")

                    recovered = self.reload_flash_keystore()
                    expected_pin = "1234" if fail_sync <= 2 else "5678"
                    rejected_pin = "5678" if fail_sync <= 2 else "1234"
                    recovered._unlock(expected_pin)
                    self.assertEqual(recovered.enc_secret, old_enc_secret)
                    recovered.lock()
                    with self.assertRaises(Exception):
                        recovered._unlock(rejected_pin)
                finally:
                    clear_testdir()

    def test_legacy_split_pin_state_migrates_without_rotating_the_data_key(self):
        clear_testdir()
        try:
            platform.maybe_mkdir("testdir")
            platform.maybe_mkdir("testdir/keystore")
            path = "testdir/keystore"
            secret = b"s" * 32
            pin = "1234"
            pin_key = tagged_hash("pin", secret)
            pin_hash = __import__("hmac").new(
                pin_key, pin.encode(), "sha256"
            ).digest()
            pin_secret = tagged_hash("pin", secret + pin.encode())
            enc_secret = b"e" * 32
            with open(path + "/secret", "wb") as f:
                f.write(secret)
            legacy = FlashKeyStore()
            legacy.path = path
            legacy.secret = secret
            legacy.save_aead(
                path + "/pin",
                plaintext=(b'{"pin":"' + pin_hash.hex().encode() +
                           b'","pin_attempts_max":10,"pin_attempts_left":7}'),
                key=secret,
            )
            with open(path + "/enc_secret", "wb") as f:
                f.write(aead_encrypt(pin_secret, b"", enc_secret))

            migrated = self.reload_flash_keystore()
            self.assertTrue(os.path.exists(path + "/pin_state"))
            self.assertFalse(os.path.exists(path + "/pin"))
            self.assertFalse(os.path.exists(path + "/enc_secret"))
            self.assertEqual(migrated.pin_attempts_left, 7)
            migrated._unlock(pin)
            self.assertEqual(migrated.enc_secret, enc_secret)
        finally:
            clear_testdir()

    def test_missing_pin_state_after_initialization_fails_closed(self):
        clear_testdir()
        try:
            self.new_flash_keystore(pin="1234")
            state_path = "testdir/keystore/pin_state"
            self.assertTrue(os.path.exists(state_path))
            os.remove(state_path)
            with self.assertRaises(platform.CriticalErrorWipeImmediately):
                self.reload_flash_keystore()
        finally:
            clear_testdir()

    def test_tenth_correct_pin_attempt_is_checked_before_wipe(self):
        clear_testdir()
        try:
            ks = self.new_flash_keystore()
            for _ in range(ks.pin_attempts_max - 1):
                with self.assertRaises(PinError):
                    ks._unlock("wrong")
            self.assertEqual(ks.pin_attempts_left, 1)
            ks._unlock("1234")
            self.assertFalse(ks.is_locked)
            self.assertEqual(ks.pin_attempts_left, ks.pin_attempts_max)
        finally:
            clear_testdir()

    def test_wrong_tenth_attempt_requests_wipe(self):
        clear_testdir()
        try:
            ks = self.new_flash_keystore()
            for _ in range(ks.pin_attempts_max - 1):
                with self.assertRaises(PinError):
                    ks._unlock("wrong")
            with self.assertRaises(platform.CriticalErrorWipeImmediately):
                ks._unlock("wrong")
            self.assertEqual(ks.pin_attempts_left, 0)
            with self.assertRaises(platform.CriticalErrorWipeImmediately):
                self.reload_flash_keystore()._unlock("1234")
        finally:
            clear_testdir()

    @unittest.skipUnless(shutil.which("bash"), "bash required")
    def test_fallback_build_is_rejected_before_build_tools_run(self):
        script = Path(__file__).resolve().parents[2] / "build_firmware.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = root / "make"
            fake.write_text("#!/bin/sh\nmkdir -p bin\nprintf '%s\\n' \"$*\" >> make.log\ntouch bin/specter-diy.bin bin/specter-diy.hex\n")
            fake.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ.get("PATH", ""))
            env["F469_DISABLE_QSPI"] = "1"
            for args in ([], ["release"], ["main", "sign"]):
                with self.subTest(args=args):
                    rejected = subprocess.run(
                        ["bash", str(script), *args], cwd=tmp, env=env,
                        capture_output=True, text=True,
                    )
                    self.assertNotEqual(rejected.returncode, 0)
                    self.assertIn("shares erase sectors with the keystore", rejected.stderr)
                    self.assertFalse((root / "make.log").exists())

    @unittest.skipUnless(shutil.which("bash"), "bash required")
    def test_assemble_rejects_hex_replaced_after_recording_the_mode(self):
        script = Path(__file__).resolve().parents[2] / "build_firmware.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bin").mkdir()
            (root / "bin/specter-diy.hex").write_text("replaced image")
            (root / "bin/f469-qspi-mode").write_text("0\nold digest\n")
            for component in ("startup", "bootloader"):
                path = root / "bootloader/build/stm32f469disco" / component / "release"
                path.mkdir(parents=True)
                (path / (component + ".hex")).touch()
            env = dict(os.environ)
            result = subprocess.run(
                ["bash", str(script), "assemble"], cwd=tmp, env=env,
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("does not match the recorded QSPI build", result.stderr)

    def test_missing_qspi_never_redirects_into_internal_flash(self):
        checked = []
        def missing_mount(path):
            checked.append(path)
            raise OSError(19)
        with patch.object(platform, "simulator", False), \
             patch.object(platform.pyb, "f469_qspi_disabled", 1, create=True), \
             patch.object(platform.os, "stat", side_effect=missing_mount):
            with self.assertRaises(OSError):
                platform.fpath("/qspi/wallets")
        self.assertEqual(checked, ["/qspi"])

    def test_platform_sync_skips_simulator_and_propagates_hardware_errors(self):
        with patch.object(platform, "simulator", True), \
             patch.object(platform.os, "sync") as os_sync:
            platform.sync()
            os_sync.assert_not_called()

        with patch.object(platform, "simulator", False), \
             patch.object(platform.os, "sync", side_effect=OSError(5)):
            with self.assertRaises(OSError):
                platform.sync()

    def test_hardware_wipe_only_calls_the_firmware_reset(self):
        with patch.object(platform, "simulator", False), \
             patch.object(platform.pyb, "specter_wipe", create=True) as request, \
             patch.object(platform, "delete_recursively") as delete:
            with self.assertRaises(RuntimeError):
                platform.wipe()
            request.assert_called_once_with()
            delete.assert_not_called()

    def test_regular_qspi_aead_replacement_recovers_without_reserving_internal_flash(self):
        clear_testdir()
        try:
            ks = get_keystore()
            with patch.object(platform, "fpath", return_value="testdir/qspi"), \
                 patch.object(platform, "is_app_storage_path", return_value=True):
                os.mkdir("testdir/qspi")
                path = "testdir/qspi/state"
                ks.save_aead(path, plaintext=b"old")
                os.rename(path, path + ".bak")
                self.assertEqual(ks.load_aead(path)[1], b"old")
                ks.save_aead(path, plaintext=b"new")
                self.assertEqual(ks.load_aead(path)[1], b"new")
        finally:
            clear_testdir()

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
                    if failure in ("rename", "post_sync"):
                        self.assertEqual(os.path.exists(final_path), failure == "post_sync")
                        self.assertEqual(os.path.exists(stage_path), failure == "rename")
                        with self.assertRaisesRegex(WalletError, "Restart"):
                            manager.add_wallet(wallet)
                        with self.assertRaisesRegex(WalletError, "Restart"):
                            manager.delete_wallet(manager.wallets[0])
                        reopened = get_wallets_app(manager.keystore, "regtest").manager
                        self.assertEqual(os.path.exists(stage_path), failure == "rename")
                        self.assertEqual(len(reopened.wallets), 2 if failure == "post_sync" else 1)
                        if failure == "post_sync":
                            with self.assertRaisesRegex(WalletError, "already exists"):
                                reopened.parse_wallet(str(wallet.descriptor))
                    else:
                        self.assertFalse(os.path.exists(final_path))
                        self.assertFalse(os.path.exists(stage_path))
                        self.assertEqual(len(manager.wallets), 1)
                    self.assertTrue(os.path.exists(manager.path + "/0/descriptor"))
                finally:
                    clear_testdir()

    def test_abandoned_wallet_staging_directory_is_preserved_without_touching_wallets(self):
        clear_testdir()
        try:
            manager = get_wallets_app(get_keystore(), "regtest").manager
            pending = manager.path + "/.pending-wallet-4"
            os.mkdir(pending)
            with open(pending + "/descriptor", "wb") as f:
                f.write(b"interrupted transaction")
            possibly_aliased = manager.path + "/.pending-wallet-0"
            os.mkdir(possibly_aliased)
            loaded = manager.load_wallets()
            self.assertEqual(len(loaded), 1)
            self.assertTrue(os.path.exists(pending))
            self.assertTrue(os.path.exists(possibly_aliased))
            self.assertEqual(manager._next_wallet_id(), 5)
            with self.assertRaisesRegex(WalletError, "Unresolved"):
                manager.delete_wallet(manager.wallets[0])
            self.assertEqual(len(manager.wallets), 1)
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
            with patch.object(platform, "is_app_storage_path", return_value=True):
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

    def test_aead_recovery_preserves_possible_fat_alias_sidecars(self):
        clear_testdir()
        try:
            ks = get_keystore()
            path = "testdir/encrypted"
            with patch.object(platform, "is_app_storage_path", return_value=True):
                ks.save_aead(path, plaintext=b"old")
                with open(path, "rb") as f:
                    stored = f.read()
                # Identical sidecar contents can mean FAT left two names for
                # one cluster chain. Recovery must preserve both names.
                for suffix in (".bak", ".tmp"):
                    with open(path + suffix, "wb") as f:
                        f.write(stored)

                ks._recover_aead_replacement(path, ks.idkey)
                with self.assertRaisesRegex(Exception, "Unresolved"):
                    ks._reserve_aead_sidecar(path, ".tmp")
                with self.assertRaisesRegex(Exception, "Unresolved"):
                    ks._reserve_aead_sidecar(path, ".bak")
                with self.assertRaisesRegex(Exception, "Unresolved"):
                    ks.save_aead(path, plaintext=b"new")
                self.assertTrue(os.path.exists(path + ".tmp"))
                self.assertTrue(os.path.exists(path + ".bak"))
                self.assertEqual(ks.load_aead(path)[1], b"old")
        finally:
            clear_testdir()

    def test_interruption_at_each_fallback_replacement_step(self):
        clear_testdir()
        try:
            ks = get_keystore()
            real_rename, real_remove = os.rename, os.remove
            for failure in ("sync1", "sync2", "sync3", "sync4", "backup", "install", "remove"):
                path = "testdir/step_" + failure
                with patch.object(platform, "is_app_storage_path", return_value=True):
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
                    with patch.object(platform, "sync", side_effect=injected_sync), \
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
            with patch.object(platform, "is_app_storage_path", return_value=True):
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
                with patch.object(platform, "is_app_storage_path", return_value=True):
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

    def test_sidecars_that_alias_each_other_are_not_deleted(self):
        clear_testdir()
        try:
            ks = get_keystore()
            path = "testdir/encrypted"
            with patch.object(platform, "is_app_storage_path", return_value=True):
                ks.save_aead(path, plaintext=b"current")
                for suffix in (".bak", ".tmp"):
                    with open(path + suffix, "wb") as f:
                        f.write(b"same old cluster chain")
                with self.assertRaisesRegex(Exception, "Unresolved"):
                    ks.save_aead(path, plaintext=b"new")
                self.assertTrue(os.path.exists(path + ".bak"))
                self.assertTrue(os.path.exists(path + ".tmp"))
                self.assertEqual(ks.load_aead(path)[1], b"current")
        finally:
            clear_testdir()

    def test_wipe_marker_is_outside_signed_firmware_range(self):
        root = Path(__file__).resolve().parents[2]
        boot_map = (root / "bootloader/platforms/stm32f469disco/common/"
                    "memory_map.ld").read_text()
        linker = (root / "f469-disco/micropython/ports/stm32/boards/"
                  "STM32F469DISC/specter_wipe.ld").read_text()
        firmware_start = 0x08020000
        firmware_size = 1408 * 1024
        marker = 0x08180000
        self.assertIn("LENGTH = 1408K", boot_map)
        self.assertIn("_specter_wipe_start = 0x08180000", linker)
        self.assertEqual(firmware_start + firmware_size, marker)
