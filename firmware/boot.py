"""Runs once at power-up, before USB starts. Changes need a replug or hard reset."""
import board
import digitalio
import microcontroller
import storage
import supervisor
import usb_cdc

SHOW_DRIVE = 0x55  # the installer stores this to get the drive once

# The name lets the udev rule recognise any HiveDeck board
supervisor.set_usb_identification("HiveDeck", "HiveDeck")

# console = REPL/print output, data = second serial port for the PC daemon
usb_cdc.enable(console=True, data=True)

# Hide the CIRCUITPY drive, unless the installer asked for it or the play/pause
# button is held while plugging in
button = digitalio.DigitalInOut(board.GP0)
button.switch_to_input(pull=digitalio.Pull.UP)
held = not button.value
button.deinit()
requested = microcontroller.nvm[0] == SHOW_DRIVE
if requested:
    microcontroller.nvm[0] = 0  # only this once
if not held and not requested:
    storage.disable_usb_drive()
