from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import platform


class MemoryWords:
    def __init__(self, words):
        self.words = words

    def __getitem__(self, address):
        if address not in self.words:
            raise OSError("option byte register unavailable")
        return self.words[address]


class PlatformSecurityStatusTest(TestCase):
    def get_write_status(self, bank1, bank2):
        words = {0x40023C14: bank1, 0x40023C18: bank2}
        with patch.object(platform, "simulator", False), patch.object(
            platform, "stm", SimpleNamespace(mem32=MemoryWords(words))
        ):
            return platform.get_flash_write_protection_status()

    def test_f469_reports_both_banks_unprotected(self):
        # Board readback: OPTCR=0x0FFFAAED, OPTCR1=0x0FFF0000.
        self.assertEqual(self.get_write_status(0x0FFFAAED, 0x0FFF0000), "disabled")

    def test_f469_reports_protection_in_either_bank(self):
        self.assertEqual(self.get_write_status(0x0FFEAAED, 0x0FFF0000), "enabled")
        self.assertEqual(self.get_write_status(0x0FFFAAED, 0x0FFE0000), "enabled")

    def test_unreadable_bank_does_not_claim_protection_is_disabled(self):
        with patch.object(platform, "simulator", False), patch.object(
            platform,
            "stm",
            SimpleNamespace(mem32=MemoryWords({0x40023C14: 0x0FFFAAED})),
        ):
            self.assertEqual(platform.get_flash_write_protection_status(), "unknown")

    def test_simulator_protection_status_is_not_applicable(self):
        with patch.object(platform, "simulator", True):
            self.assertEqual(platform.get_flash_write_protection_status(), "not applicable")

    def test_bootloader_lock_is_unknown_without_hardware_attestation(self):
        self.assertEqual(platform.get_bootloader_lock_status(), "unknown")
