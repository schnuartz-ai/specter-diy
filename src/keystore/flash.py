import os
import sys
import json
import hmac
import hashlib
import platform

from .core import KeyStoreError, PinError
from .ram import RAMKeyStore
from platform import CriticalErrorWipeImmediately
from binascii import hexlify, unhexlify
from rng import get_random_bytes
from embit import ec, bip39, bip32
from helpers import tagged_hash, consteq
from helpers import aead_encrypt, aead_decrypt
from gui.screens import Alert, PinScreen, Menu, MnemonicScreen, InputScreen


class FlashKeyStore(RAMKeyStore):
    """
    KeyStore that stores secrets in Flash of the MCU.
    By default the bitcoin secret is not stored in Flash,
    so the device operates in amnesic mode.
    To save the key on the flash
    you need to call `save_mnemonic` method.
    At most one mnemonic can be stored.
    Trezor's security model.
    """

    NAME = "Internal storage"
    NOTE = "Uses internal memory of the microcontroller for all keys."
    # Button to go to storage menu
    # Menu is implemented in async storage_menu function
    storage_button = "Flash storage"
    load_button = "Load key from internal memory"

    def __init__(self):
        super().__init__()
        self._is_locked = True
        # PIN is not the user PIN itself
        # but a hmac of internal secret with user's PIN
        # see _unlock() method for details
        self.pin = None
        self._pin_attempts_max = 10
        self._pin_attempts_left = 10
        # Only the boot that created the device secret may initialize a
        # missing PIN state. Once persisted, a missing state is corruption.
        self._secret_created_this_boot = False
        # PIN secret derived from PIN and internal secret
        # tagged_hash("pin", self.secret+pin.encode())
        self.pin_secret = None
        # The PIN hash, retry counter and PIN-encrypted data key are committed
        # together in one authenticated state file.
        self._enc_secret_ciphertext = None

    def load_state(self):
        """Load one atomic PIN/key state, migrating the legacy two-file form."""
        state_path = self.path + "/pin_state"
        try:
            if (self._aead_file_exists(state_path) or
                    self._aead_sidecar_paths(state_path, ".bak")):
                _, data = self.load_aead(state_path, self.secret)
                self._apply_pin_state(self._decode_pin_state(data))
                self._secret_created_this_boot = False
                return

            pin_path = self.path + "/pin"
            enc_path = self.path + "/enc_secret"
            if not platform.path_exists_strict(pin_path):
                # The secret is written first during initial setup. Only that
                # same boot may finish initializing an empty keystore; on a
                # later boot a missing state must never silently reset a PIN.
                if (not self._secret_created_this_boot or
                        platform.path_exists_strict(enc_path) or
                        any(entry[0].lower().startswith("reckless")
                            for entry in os.ilistdir(self.path))):
                    raise KeyStoreError("Missing PIN state in existing keystore")
                self.pin = None
                self._pin_attempts_max = 10
                self._pin_attempts_left = 10
                self._enc_secret_ciphertext = None
                self.save_state()
                return

            # Migrate the legacy split files without deleting them until the
            # combined replacement is synced and read back successfully.
            _, data = self.load_aead(pin_path, self.secret)
            legacy = json.loads(data.decode())
            legacy["version"] = 1
            self.pin = unhexlify(legacy["pin"]) if legacy["pin"] is not None else None
            self._pin_attempts_max = legacy["pin_attempts_max"]
            self._pin_attempts_left = legacy["pin_attempts_left"]
            if platform.path_exists_strict(enc_path):
                with open(enc_path, "rb") as f:
                    self._enc_secret_ciphertext = f.read()
            else:
                self._enc_secret_ciphertext = None
            expected = self._current_pin_state()
            self.save_state()
            if self._current_pin_state() != expected:
                raise KeyStoreError("PIN state migration did not persist")
            for path in (pin_path, enc_path):
                try:
                    os.remove(path)
                except OSError:
                    pass
            platform.sync()
        except Exception as e:
            raise CriticalErrorWipeImmediately("Could not verify the PIN state: %s" % e)

    def _decode_pin_state(self, data):
        obj = json.loads(data.decode())
        if not isinstance(obj, dict) or obj.get("version") != 1:
            raise KeyStoreError("Unsupported PIN state format")
        pin_hex = obj.get("pin")
        pin = unhexlify(pin_hex) if pin_hex is not None else None
        if pin is not None and len(pin) != 32:
            raise KeyStoreError("Invalid PIN state hash")
        attempts_max = obj.get("pin_attempts_max")
        attempts_left = obj.get("pin_attempts_left")
        if (type(attempts_max) is not int or type(attempts_left) is not int or
                not 1 <= attempts_max <= 255 or
                not 0 <= attempts_left <= attempts_max):
            raise KeyStoreError("Invalid PIN attempt state")
        enc_hex = obj.get("enc_secret")
        ciphertext = unhexlify(enc_hex) if enc_hex is not None else None
        if pin is None and ciphertext is not None:
            raise KeyStoreError("Encryption key exists without a PIN")
        return pin, attempts_max, attempts_left, ciphertext

    def _apply_pin_state(self, state):
        (self.pin, self._pin_attempts_max, self._pin_attempts_left,
         self._enc_secret_ciphertext) = state
        self.enc_secret = None
        self.pin_secret = None

    def _current_pin_state(self):
        return (self.pin, self._pin_attempts_max, self._pin_attempts_left,
                self._enc_secret_ciphertext)

    def create_empty_pin_file(self):
        self.pin = None
        self._pin_attempts_max = 10
        self._pin_attempts_left = 10
        self.save_state()

    def create_new_secret(self, path):
        """Generate new secret and default PIN config"""
        super().create_new_secret(path)
        self._secret_created_this_boot = True
        # set pin object
        self.create_empty_pin_file()
        return self.secret

    @property
    def is_pin_set(self):
        return self.pin is not None

    @property
    def pin_attempts_left(self):
        return self._pin_attempts_left

    @property
    def pin_attempts_max(self):
        return self._pin_attempts_max

    @property
    def is_locked(self):
        return self.is_pin_set and self._is_locked

    @property
    def is_ready(self):
        return (
            (self.pin_secret is not None)
            and (self.enc_secret is not None)
            and (not self.is_locked)
            and (self.fingerprint is not None)
        )

    def _unlock(self, pin):
        """
        Unlock the keystore, raises PinError if PIN is invalid.
        Raises CriticalErrorWipeImmediately if no attempts left.
        """
        # if anything goes wrong here - wipe
        if self._pin_attempts_left <= 0:
            raise CriticalErrorWipeImmediately("No PIN attempts left")
        try:
            # decrease the counter
            self._pin_attempts_left -= 1
            self.save_state()
        except Exception as e:
            raise CriticalErrorWipeImmediately(str(e))
        # calculate hmac with entered PIN
        key = tagged_hash("pin", self.secret)
        pin_bytes = pin.encode() if isinstance(pin, str) else pin
        pin_hmac = hmac.new(key=key, msg=pin_bytes, digestmod="sha256").digest()
        # check hmac is the same (constant-time compare, L6 - do not replace with == / !=)
        if not consteq(pin_hmac, self.pin):
            if self._pin_attempts_left <= 0:
                raise CriticalErrorWipeImmediately("No PIN attempts left")
            raise PinError(
                "Invalid PIN!\n%d of %d attempts left..."
                % (self._pin_attempts_left, self._pin_attempts_max)
            )
        self._pin_attempts_left = self._pin_attempts_max
        try:
            self.save_state()
            # derive PIN keys for reckless storage
            self.pin_secret = tagged_hash("pin", self.secret + pin_bytes)
            self.load_enc_secret()
        except Exception as e:
            self._is_locked = True
            self.pin_secret = None
            self.enc_secret = None
            raise CriticalErrorWipeImmediately("Could not verify unlock state: %s" % e)
        self._is_locked = False

    def load_enc_secret(self):
        if self._enc_secret_ciphertext is not None:
            _, secret = aead_decrypt(self._enc_secret_ciphertext, self.pin_secret)
            if len(secret) != 32:
                raise KeyStoreError("Invalid encryption secret")
        else:
            if any(entry[0].lower().startswith("reckless")
                   for entry in os.ilistdir(self.path)):
                raise KeyStoreError("Missing encryption secret for stored key")
            # create new key if it doesn't exist
            secret = get_random_bytes(32)
            self._enc_secret_ciphertext = aead_encrypt(
                self.pin_secret, b"", secret
            )
            self.save_state()
        self.enc_secret = secret

    def lock(self):
        """Locks the keystore, requires PIN to unlock"""
        self._is_locked = True
        return self.is_locked

    def clear_secrets(self):
        super().clear_secrets()
        self.pin = None
        self.pin_secret = None
        self._enc_secret_ciphertext = None

    def _change_pin(self, old_pin, new_pin):
        self._unlock(old_pin)
        self._set_pin(new_pin)

    def save_state(self):
        """Atomically save PIN verification and encrypted data-key state."""
        pin = hexlify(self.pin).decode() if self.pin is not None else None
        obj = {
            "version": 1,
            "pin": pin,
            "pin_attempts_max": self._pin_attempts_max,
            "pin_attempts_left": self._pin_attempts_left,
            "enc_secret": (hexlify(self._enc_secret_ciphertext).decode()
                           if self._enc_secret_ciphertext is not None else None),
        }
        data = json.dumps(obj).encode()
        expected = self._current_pin_state()
        state_path = self.path + "/pin_state"
        self.save_aead(state_path, plaintext=data, key=self.secret)
        if not platform.path_exists_strict(state_path):
            raise CriticalErrorWipeImmediately("PIN state missing after write")
        _, persisted = self.load_aead(state_path, self.secret)
        actual = self._decode_pin_state(persisted)
        if expected != actual:
            raise CriticalErrorWipeImmediately("PIN state write did not persist")
        self._secret_created_this_boot = False

    def _set_pin(self, pin):
        """Commit the new PIN and data-key wrapper in one state replacement."""
        pin_text = pin.decode() if isinstance(pin, bytes) else str(pin)
        pin_bytes = pin_text.encode()
        key = tagged_hash("pin", self.secret)
        next_pin = hmac.new(key=key, msg=pin_bytes, digestmod="sha256").digest()
        next_pin_secret = tagged_hash("pin", self.secret + pin_bytes)
        next_enc_secret = self.enc_secret or get_random_bytes(32)
        next_ciphertext = aead_encrypt(next_pin_secret, b"", next_enc_secret)
        previous = self._current_pin_state()
        previous_pin_secret, previous_enc_secret = self.pin_secret, self.enc_secret
        previous_locked = self._is_locked
        self.pin = next_pin
        self._pin_attempts_left = self._pin_attempts_max
        self.pin_secret = next_pin_secret
        self.enc_secret = next_enc_secret
        self._enc_secret_ciphertext = next_ciphertext
        self._is_locked = False
        try:
            self.save_state()
        except Exception:
            self._apply_pin_state(previous)
            self.pin_secret = previous_pin_secret
            self.enc_secret = previous_enc_secret
            self._is_locked = previous_locked
            raise

    @property
    def flashpath(self):
        """Path to store bitcoin key"""
        return self.path

    async def init(self, show_fn, show_loader):
        """
        Waits for keystore media
        and loads internal secret and PIN state
        """
        self.show = show_fn
        self.show_loader = show_loader
        platform.maybe_mkdir(self.path)
        self.load_secret(self.path)
        self.load_state()
        # the rest we can get from parent
        await super().init(show_fn, show_loader)

    def fileprefix(self, path):
        if path is self.flashpath:
            return 'reckless'

        hexid = hexlify(tagged_hash("sdid", self.secret)[:4]).decode()
        return "specterdiy%s" % hexid


    async def save_mnemonic(self):
        if self.is_locked:
            raise KeyStoreError("Keystore is locked")
        if self.mnemonic is None:
            raise KeyStoreError("Recovery phrase is not loaded")

        path = self.flashpath
        filename = await self.get_input(suggestion=self.mnemonic.split()[0])
        if filename is None:
            return

        fullpath = "%s/%s.%s" % (path, self.fileprefix(path), filename)

        if platform.file_exists(fullpath):
            scr = Prompt(
                "\n\nFile already exists: %s\n" % filename,
                "Would you like to overwrite this file?",
            )
            res = await self.show(scr)
            if res is False:
                return

        self.save_aead(fullpath, plaintext=self.mnemonic.encode(),
                       key=self.enc_secret)
        # check it's ok
        await self.load_mnemonic(fullpath)
        # return the full file name incl. prefix if saved to SD card, just the name if on flash
        return filename

    @property
    def is_key_saved(self):
        flash_files = [
            f[0] for f in os.ilistdir(self.flashpath)
            if f[0].lower().startswith(self.fileprefix(self.flashpath))
        ]
        flash_exists = (len(flash_files) > 0)
        return flash_exists

    async def load_mnemonic(self, file=None):
        if self.is_locked:
            raise KeyStoreError("Keystore is locked")

        if file is None:
            file = await self.select_file()
            if file is None:
                return False

        if not platform.file_exists(file):
            raise KeyStoreError("Key is not saved")
        _, data = self.load_aead(file, self.enc_secret)

        self.set_mnemonic(data.decode(), "")
        return True

    async def select_file(self):

        buttons = [(None, 'Internal storage')]
        buttons += self.load_files(self.flashpath)

        return await self.show(Menu(buttons, title="Select a file", last=(None, "Cancel")))

    def load_files(self, path):
        buttons = []
        files = [f[0] for f in os.ilistdir(path) if f[0].startswith(self.fileprefix(path))]

        if len(files) == 0:
            buttons += [(None, 'No files found')]
        else:
            files.sort()
            for file in files:
                displayname = file.replace(self.fileprefix(path), "")
                if displayname is "":
                    displayname = "Default"
                else:
                    displayname = displayname[1:]  # strip first character
                buttons += [("%s/%s" % (path, file), displayname)]
        return buttons

    async def delete_mnemonic(self):
        file = await self.select_file()
        if file is None:
            return False
        if not platform.file_exists(file):
            raise KeyStoreError("File not found.")
        try:
            os.remove(file)
        except Exception as e:
            print(e)
            raise KeyStoreError("Failed to delete file '%s'" % file)
        finally:
            return True

    async def get_input(
            self,
            title="Enter a name for this seed",
            note="Naming your seeds allows you to store multiple.\n"
                 "Give each seed a unique name!",
            suggestion="",
    ):
        scr = InputScreen(title, note, suggestion, min_length=1, strip=True)
        await self.show(scr)
        return scr.get_value()


    async def storage_menu(self, title="Manage keys on internal flash"):
        """Manage storage, return True if new key was loaded"""
        buttons = [
            # id, text
            (None, title),
            (0, "Save key"),
            (1, "Load key"),
            (2, "Delete key"),
        ]

        # we stay in this menu until back is pressed
        while True:
            # wait for menu selection
            menuitem = await self.show(Menu(buttons, last=(255, None)))
            # process the menu button:
            # back button
            if menuitem == 255:
                return False
            elif menuitem == 0:
                filename = await self.save_mnemonic()
                if filename:
                    await self.show(
                        Alert("Success!", "Your key is stored now.\n\nName: %s" % filename, button_text="OK")
                    )
            elif menuitem == 1:
                if await self.load_mnemonic():
                    await self.show(
                        Alert("Success!", "Your key is loaded.", button_text="OK")
                    )
                return True
            elif menuitem == 2:
                if await self.delete_mnemonic():
                    await self.show(
                        Alert("Success!", "Your key is deleted.", button_text="OK")
                    )
