"""Runs once at power-up, before USB starts. Changes need a replug or hard reset."""
import usb_cdc

# console = REPL/print output, data = second serial port for the PC daemon
usb_cdc.enable(console=True, data=True)
