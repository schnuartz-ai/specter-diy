# detect if it's a hardware device or linuxport
import sys
import os
import pyb

simulator = (sys.platform in ["linux", "darwin"])
# Build metadata injected at boot time. Defaults represent the minimum
# information we can know without platform-specific boot scripts.
build_type = "unknown"

if simulator:
    build_type = "unix"

try:
    import config
except:
    import config_default as config

if not simulator:
    import sdram
    import stm

    sdram.init()
else:
    _PREALLOCATED = bytes(0x100000)
    stm = None

# injected by the boot.py
i2c = None # I2C to talk to the battery


class CriticalErrorWipeImmediately(Exception):
    """
    This exception should be raised when device needs to be wiped
    because something terrible happened
    """

    pass


def maybe_mkdir(path):
    try:
        os.mkdir(path)
    except:
        pass
    if not simulator:
        os.sync()


class SDCard:
    _mounted = False

    def __init__(self, sd = None, led = None):
        self._sd = sd
        self._led = led
        if led is not None:
            led.off()

    @property
    def is_present(self):
        """
        Checks if SD card is inserted
        """
        # simulator
        if self._sd is None:
            return True
        return self._sd.present()

    def mount(self):
        """Mounts SD card"""
        if not self.is_present:
            raise RuntimeError("SD card is not present")
        if self._sd is None:
            return
        if self._led is not None:
            self._led.on()
        self._sd.power(True)
        os.mount(self._sd, "/sd")
        self._mounted = True

    def open(self, filename, *args, **kwargs):
        return open(
            fpath("/sd/" + filename.lstrip("/")),
            *args, **kwargs
        )

    def file_exists(self, filename) -> bool:
        return file_exists(fpath("/sd/" + filename.lstrip("/")))

    def unmount(self):
        """Unmounts SD card"""
        # sync file system before unmounting
        if not self._mounted:
            return
        self._mounted = False
        if self._sd is None:
            return
        os.sync()
        os.umount("/sd")
        self._sd.power(False)
        if self._led is not None:
            self._led.off()

    def __enter__(self):
        self.mount()
        return self

    def __exit__(self, *args, **kwargs):
        self.unmount()


def fpath(fname):
    """A small function to avoid % storage_root everywhere"""
    # A missing QSPI mount must remain visible; never alias wallet data to the
    # internal flash that holds the keystore.
    if not simulator and (fname == "/qspi" or fname.startswith("/qspi/")):
        os.stat("/qspi")
    return "%s%s" % (config.storage_root, fname)


def is_app_storage_path(path):
    qspi = fpath("/qspi") if simulator else "/qspi"
    return path == qspi or path.startswith(qspi + "/")


if simulator:
    # create folders for simulator
    maybe_mkdir(config.storage_root)
    maybe_mkdir(fpath("/flash"))
    maybe_mkdir(fpath("/qspi"))
    maybe_mkdir(fpath("/sd"))
    sdcard = SDCard(None, None)
else:
    storage_root = ""
    sdcard = SDCard(pyb.SDCard(), pyb.LED(4))

def get_git_info():
    """Return repository metadata embedded into the firmware build."""

    repo = "unknown"
    branch = "unknown"
    commit = "unknown"

    try:
        from git_info import REPOSITORY, BRANCH, COMMIT

        if REPOSITORY:
            repo = REPOSITORY
        if BRANCH:
            branch = BRANCH
        if COMMIT:
            commit = COMMIT
    except:
        pass

    return repo, branch, commit


def get_version() -> str:
    # version is coming from boot.py if running on the hardware
    try:
        ver = version.split(">")[1].split("</")[0]
        major = int(ver[:2])
        minor = int(ver[2:5])
        patch = int(ver[5:8])
        rc = int(ver[8:])
        ver = "%d.%d.%d" % (major, minor, patch)
        if rc != 99:
            ver += "-rc%d" % rc
        return ver
    except:
        return "unknown"


def get_bootloader_lock_status() -> str:
    """Return unknown until the hardware exposes a verifiable lock state.

    Boot mode and flash write-protection option bytes do not prove that the
    secure bootloader's integrity checks are enabled, so neither is used as a
    proxy for this status.
    """
    return "unknown"


def get_build_type() -> str:
    return build_type


def get_firmware_boot_mode() -> str:
    """Return boot mode based on the current vector table address."""

    if simulator:
        return "simulator"

    try:
        vtor = stm.mem32[0xE000ED08]
    except Exception:
        return "unknown"

    if vtor >= 0x08020000:
        return "bootloader"
    if vtor >= 0x08000000:
        return "open"
    return "unknown"


def get_flash_read_protection_status() -> str:
    """Return human readable read protection status."""

    if simulator:
        return "not applicable"

    try:
        option_control = stm.mem32[0x40023C14]
    except Exception:
        return "unknown"

    read_level = (option_control >> 8) & 0xFF

    if read_level == 0xAA:
        return "disabled"
    if read_level == 0xCC:
        return "enabled (level 2)"
    return "enabled (level 1)"


def get_flash_write_protection_status() -> str:
    """Return human readable write protection status."""

    if simulator:
        return "not applicable"

    try:
        option_control = stm.mem32[0x40023C14]
    except Exception:
        return "unknown"

    # F469 has 12 sectors in each flash bank. The nWRP fields use 1 for an
    # unprotected sector and occupy bits 27:16 in both option-control words.
    bank1_nwrp = (option_control >> 16) & 0xFFF
    try:
        option_control_1 = stm.mem32[0x40023C18]
    except Exception:
        # Without the second bank's option bytes, a complete status cannot be
        # reported safely as disabled.
        return "unknown"
    bank2_nwrp = (option_control_1 >> 16) & 0xFFF

    if bank1_nwrp == 0xFFF and bank2_nwrp == 0xFFF:
        return "disabled"
    return "enabled"

def mount_sdram():
    path = fpath("/ramdisk")
    if simulator:
        # not a real RAM on simulator
        maybe_mkdir(path)
        # cleanup
        delete_recursively(path)
    else:
        bdev = sdram.RAMDevice(512)
        os.VfsFat.mkfs(bdev)
        os.mount(bdev, path)
    return path

def get_preallocated_ram():
    """Returns pointer and size of preallocated memory"""
    if simulator:
        import ctypes
        return ctypes.addressof(_PREALLOCATED), len(_PREALLOCATED)
    else:
        return sdram.preallocated_ptr(), sdram.preallocated_size()

def sync():
    # The Unix simulator has no os.sync(); its files are test fixtures and do
    # not need a hardware persistence barrier. On-device, propagate failures so
    # callers never treat an unflushed write as durable.
    if simulator:
        return
    os.sync()


def path_exists_strict(path):
    """Only ENOENT is absence; propagate actual storage failures."""
    try:
        os.stat(path)
        return True
    except OSError as e:
        if e.args and e.args[0] == 2:
            return False
        raise


def aead_sidecar_paths(path, suffix):
    if "/" in path:
        directory, filename = path.rsplit("/", 1)
        if not directory:
            directory = "/"
    else:
        directory, filename = ".", path

    prefix = (filename + suffix).lower()
    try:
        entries = os.ilistdir(directory)
    except OSError as e:
        if e.args and e.args[0] == 2:  # ENOENT
            return []
        raise

    matches = []
    for entry in entries:
        name = entry[0]
        folded = name.lower()
        if folded != prefix:
            if not folded.startswith(prefix + "."):
                continue
            number = folded[len(prefix) + 1:]
            if not number.isdigit():
                continue
        # Order is deliberately irrelevant: multiple backups are ambiguous.
        matches.append(directory.rstrip("/") + "/" + name)

    return sorted(matches)

def aead_storage_exists(path):
    """Detect the current file and every recoverable backup name."""
    return path_exists_strict(path) or bool(aead_sidecar_paths(path, ".bak"))


def assert_no_storage_sidecars(path):
    """Do not recursively unlink entries that may share FAT cluster chains."""
    for entry in os.ilistdir(path):
        name = entry[0]
        if name in (".", ".."):
            continue
        parts = name.lower().split(".")
        if (name.lower().startswith(".pending-wallet-") or
                parts[-1] in ("bak", "tmp") or
                (len(parts) > 2 and parts[-1].isdigit() and parts[-2] in ("bak", "tmp"))):
            raise OSError("Unresolved storage recovery entries; export data before resetting")
        if entry[1] == 0x4000:
            assert_no_storage_sidecars(path.rstrip("/") + "/" + name)


def file_exists(fname: str) -> bool:
    try:
        with open(fname, "rb"):
            pass
        return True
    except:
        return False


def delete_recursively(path, include_self=False):
    # remove trailing slash
    if path is None:
        raise RuntimeError("Path is not specified")
    path = path.rstrip("/")
    files = os.ilistdir(path)
    for _file in files:
        if _file[0] in [".", ".."]:
            continue
        f = "%s/%s" % (path, _file[0])
        # regular file
        if _file[1] == 0x8000:
            os.remove(f)
        # directory
        elif _file[1] == 0x4000:
            delete_recursively(f)
            os.rmdir(f)

    files = os.ilistdir(path)
    num_of_files = sum(1 for _ in files)
    if (num_of_files == 2 and simulator) or num_of_files == 0:
        """
        Directory is empty - it contains exactly 2 directories -
        current directory and parent directory (unix) or
        0 directories (stm32)
        """
        if include_self:
            os.rmdir(path)
        return True
    raise RuntimeError("Failed to delete folder %s" % path)


if not simulator:
    stlk = pyb.UART("YB", 9600)

def enable_usb():
    pyb.usb_mode("VCP")

def disable_usb():
    pyb.usb_mode(None)

def set_usb_mode(dev=False, usb=False):
    if simulator:
        print("dev:", dev, ", usb:", usb)
    # now get correct mode
    if usb: # and not dev:
        pyb.usb_mode("VCP")
        if not simulator:
            os.dupterm(None, 0)
            os.dupterm(None, 1)
    # elif usb and dev:
    #     pyb.usb_mode("VCP+MSC")
    #     if not simulator:
    #         # duplicate repl to stlink
    #         # as usb is busy for communication
    #         os.dupterm(stlk, 0)
    #         os.dupterm(None, 1)
    # elif not usb and dev:
    #     pyb.usb_mode("VCP+MSC")
    #     usb = pyb.USB_VCP()
    #     if not simulator:
    #         os.dupterm(None, 0)
    #         os.dupterm(usb, 1)
    else:
        pyb.usb_mode(None)
        if not simulator:
            os.dupterm(None, 0)
            os.dupterm(None, 1)


def reboot():
    if simulator:
        sys.exit()
    else:
        pyb.hard_reset()


def take_completed_wipe():
    take = getattr(pyb, "specter_take_completed_wipe", None)
    return not simulator and take is not None and take()


def wipe():
    if not simulator:
        # The firmware commits the wipe request before it resets and clears
        # storage during boot, before mounting any filesystem.
        pyb.specter_wipe()
        raise RuntimeError("Factory reset did not restart the device")

    for path in ("/flash", "/qspi"):
        delete_recursively(fpath(path))
    reboot()


def usb_connected():
    if simulator:
        return True
    return bool(pyb.Pin.board.USB_VBUS.value())

BATTERY_TABLE = [
    (4.2,  100),
    (4.0,  75),
    (3.85, 50),
    (3.75, 35),
    (3.6,  0),
]

def get_battery_status():
    # simulator or no i2c
    if i2c is None:
        return None, None
    try:
        # check if battery monitor exists
        if 112 not in i2c.scan():
            return None, None
        voltage = int.from_bytes(i2c.mem_read(2, 112, 8),'little')*2.44e-3
        level = 0
        for i, (v, lvl) in enumerate(BATTERY_TABLE):
            if voltage > v:
                # max voltage
                if i == 0:
                    level = lvl
                    break
                # linear interpolation
                prevV, prevLvl = BATTERY_TABLE[i-1]
                level = int(lvl + (prevLvl-lvl)*(voltage-v)/(prevV-v))
                break
        charging = (int.from_bytes(i2c.mem_read(2, 112, 6),'little') < 8192)
        return level, charging
    except Exception as e:
        print(e)
        return None, None
