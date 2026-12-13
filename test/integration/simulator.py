# This is a micropython file to start Specter Simulator
import sys
if sys.implementation.name != "micropython":
	print("This file should run from micropython!")
	sys.exit(1)
sys.path.append('../../src')
sys.path.insert(1, '../../f469-disco/libs/common/embit/src')
sys.path.append('../../f469-disco/libs/common')
sys.path.append('../../f469-disco/libs/unix')
sys.path.append('../../f469-disco/usermods/udisplay_f469/display_unixport')

# make sure USB is enabled
from hosts.usb import USBHost
# The integration controller connects over the simulator's USB TCP socket.
# Enable that host only in this test harness; production still starts disabled.
USBHost.DEFAULT_SETTINGS = {"enabled": True}

import main
# run on the regtest
main.main(network="regtest")
