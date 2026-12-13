from unittest import TestCase
from keystore import FlashKeyStore, PinError
import os
import platform

TEST_DIR = "testdir"

def init_keystore(ks):
    platform.maybe_mkdir(ks.path)
    ks.load_secret(ks.path)
    ks.load_state()
    ks.initialized = True

class FlashKeyStoreTest(TestCase):

    def get_keystore(self):
        """Clean up the test folder and create fresh keystore"""
        try:
            platform.delete_recursively(TEST_DIR)
            os.rmdir(TEST_DIR)
        except:
            pass
        FlashKeyStore.path = TEST_DIR
        return FlashKeyStore()

    def test_create_config(self):
        """Test initial config creation"""
        ks = self.get_keystore()
        init_keystore(ks)
        files = [f[0] for f in os.ilistdir(TEST_DIR)]
        self.assertTrue("secret" in files)
        self.assertTrue("pin_state" in files)
        self.assertEqual(ks.is_pin_set, False)
        self.assertEqual(ks.pin_attempts_left, ks.pin_attempts_max)
        self.assertTrue(ks.pin_attempts_left is not None)

    def test_change_secret(self):
        """Test wipe exception if secret is changed"""
        # create keystore
        ks = self.get_keystore()
        init_keystore(ks)
        files = [f[0] for f in os.ilistdir(TEST_DIR)]
        self.assertTrue("secret" in files)
        self.assertTrue("pin_state" in files)
        # now change secret value
        with open(TEST_DIR+"/secret", "wb") as f:
            # a different value
            f.write(b"5"*32)
        ks = FlashKeyStore()
        # check it raises
        with self.assertRaises(platform.CriticalErrorWipeImmediately):
            init_keystore(ks)
        # Only the firmware's persistent reset path may erase these files.
        files = [f[0] for f in os.ilistdir(TEST_DIR)]
        self.assertTrue("secret" in files)
        self.assertTrue("pin_state" in files)

    def test_pin_verification(self):
        """Correct PIN unlocks, incorrect PIN is rejected (L6 constant-time comparison)"""
        import hmac
        from helpers import tagged_hash

        ks = self.get_keystore()
        init_keystore(ks)
        pin = "1234"
        key = tagged_hash("pin", ks.secret)
        ks.pin = hmac.new(key=key, msg=pin.encode(), digestmod="sha256").digest()
        ks.save_state()

        # correct PIN unlocks and resets the attempt counter
        ks._unlock(pin)
        self.assertFalse(ks.is_locked)
        self.assertEqual(ks.pin_attempts_left, ks.pin_attempts_max)

        # wrong PIN is rejected and consumes one attempt, without wiping
        ks.lock()
        attempts_before = ks.pin_attempts_left
        with self.assertRaises(PinError):
            ks._unlock("0000")
        self.assertTrue(ks.is_locked)
        self.assertEqual(ks.pin_attempts_left, attempts_before - 1)

        # correct PIN still works afterwards
        ks._unlock(pin)
        self.assertFalse(ks.is_locked)

    def test_change_pin_file(self):
        """Test wipe exception if pin state changed"""
        # create keystore
        ks = self.get_keystore()
        init_keystore(ks)
        # load signed pin state
        with open(TEST_DIR+"/pin_state", "rb") as f:
            # a different value
            content = f.read()
        # set invalid value
        content = content[1:] + b"1"
        # write new state
        with open(TEST_DIR+"/pin_state", "wb") as f:
            # a different value
            f.write(content)
        ks = FlashKeyStore()
        # check it raises
        with self.assertRaises(platform.CriticalErrorWipeImmediately):
            init_keystore(ks)
        # Only the firmware's persistent reset path may erase these files.
        files = [f[0] for f in os.ilistdir(TEST_DIR)]
        self.assertTrue("secret" in files)
        self.assertTrue("pin_state" in files)

    def test_missing_secret_does_not_reinitialize_existing_keystore(self):
        ks = self.get_keystore()
        init_keystore(ks)
        os.remove(TEST_DIR + "/secret")
        with self.assertRaises(platform.CriticalErrorWipeImmediately):
            init_keystore(FlashKeyStore())
        self.assertFalse(platform.path_exists_strict(TEST_DIR + "/secret"))

    def test_missing_pin_does_not_reinitialize_existing_encryption_secret(self):
        ks = self.get_keystore()
        init_keystore(ks)
        os.remove(TEST_DIR + "/pin_state")
        with open(TEST_DIR + "/enc_secret", "wb") as f:
            f.write(b"existing state")
        with self.assertRaises(platform.CriticalErrorWipeImmediately):
            init_keystore(FlashKeyStore())
        self.assertFalse(platform.path_exists_strict(TEST_DIR + "/pin_state"))

    def test_missing_pin_write_readback_is_not_first_boot(self):
        ks = self.get_keystore()
        init_keystore(ks)
        original = ks.save_aead
        def drop_pin(path, *args, **kwargs):
            if path == TEST_DIR + "/pin_state":
                os.remove(path)
            else:
                return original(path, *args, **kwargs)
        ks.save_aead = drop_pin
        with self.assertRaises(platform.CriticalErrorWipeImmediately):
            ks.save_state()
        self.assertFalse(platform.path_exists_strict(TEST_DIR + "/pin_state"))
