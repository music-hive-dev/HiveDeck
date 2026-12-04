#!/usr/bin/python3
"""HiveDeck installer for Fedora. Run it as your normal user, not with sudo.

install.py              install or update everything
install.py --board      update only the board
install.py --uninstall  remove HiveDeck from the board and the PC
"""
import glob
import hashlib
import json
import os
import select
import shlex
import shutil
import subprocess
import sys
import time
import tty
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = Path.home() / ".local/share/hivedeck"
MENUS = [Path.home() / ".local/share/applications" / name
         for name in ("hivedeck-settings.desktop", "hivedeck-uninstall.desktop")]
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "hivedeck"
UNIT = Path.home() / ".config/systemd/user/hivedeck.service"
FONTS = Path.home() / ".local/share/fonts/hivedeck"  # from fonts/: Pretendard JP for CJK
RULE = Path("/etc/udev/rules.d/70-hivedeck.rules")
PACKAGES = [
    "playerctl", "python3-gobject", "python3-cairo", "python3-pillow",
    "python3-pyserial", "pango", "open-sans-fonts", "google-noto-sans-cjk-vf-fonts",
    "python3-pyside6",
    "rsms-inter-fonts", "jetbrains-mono-fonts",  # used by the built-in MusicHive style
]
# The bundled libraries in firmware/lib only work with CircuitPython 10
CIRCUITPYTHON = "10."
UF2_URL = (
    "https://downloads.circuitpython.org/bin/raspberry_pi_pico/en_US/"
    "adafruit-circuitpython-raspberry_pi_pico-en_US-10.3.2.uf2"
)
UF2_SHA256 = "e62df4b66a4f2f68c5920dbca151e1a2caccb66bd1de7545e8d3fe19cfc7b913"


class Problem(Exception):
    """Something the user needs to know; shown without a traceback."""


def step(text):
    print(f"\n==> {text}", flush=True)


def run(*command, check=True):
    result = subprocess.run(command, capture_output=True, text=True)
    if check and result.returncode:
        raise Problem(f"{shlex.join(command)} failed:\n{result.stderr.strip()}")
    return result


def as_root(script):
    """One password prompt for all commands in the script."""
    tool = ["pkexec"] if shutil.which("pkexec") else ["sudo"]
    if subprocess.run([*tool, "sh", "-ec", script]).returncode:
        raise Problem("The administrator step failed or was cancelled.")


# --- PC ---


def install_system():
    step("System packages and USB rule")
    missing = [p for p in PACKAGES if run("rpm", "-q", p, check=False).returncode]
    rule = (HERE / "system" / RULE.name).read_text()
    commands = []
    if missing:
        print("Installing:", ", ".join(missing))
        commands.append("dnf install -y " + shlex.join(missing))
    if not RULE.exists() or RULE.read_text() != rule:
        # The rule travels inside the command, not as a user-writable file
        commands.append(f"printf %s {shlex.quote(rule)} > {RULE}")
        commands.append(f"chmod 644 {RULE}; restorecon {RULE} || true")
        commands.append("udevadm control --reload")
        commands.append("udevadm trigger --subsystem-match=tty --settle")
    if commands:
        print("Please enter your password in the window that opens.")
        as_root("\n".join(commands))
    else:
        print("Already up to date.")


def install_daemon():
    step("Background service")
    APP.mkdir(parents=True, exist_ok=True)
    for pattern in ("*.py", "*.json"):  # code and the built-in styles
        for file in (HERE / "daemon").glob(pattern):
            shutil.copy(file, APP)
    shutil.copytree(HERE / "fonts", FONTS, dirs_exist_ok=True)
    run("fc-cache", str(FONTS), check=False)
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(HERE / "system" / UNIT.name, UNIT)
    # For uninstalling without the project folder
    shutil.copy(HERE / "install.py", APP)
    shutil.copytree(HERE / "firmware", APP / "firmware", dirs_exist_ok=True)
    for menu in MENUS:
        menu.parent.mkdir(parents=True, exist_ok=True)
        entry = (HERE / "system" / menu.name).read_text()
        menu.write_text(entry.replace("@APP@", str(APP)))
    run("systemctl", "--user", "daemon-reload")
    run("systemctl", "--user", "enable", "hivedeck")
    run("systemctl", "--user", "restart", "hivedeck")
    print("Installed; it starts by itself when you log in.")


def ask(question):
    return input(f"{question} [y/N] ").strip().lower() == "y"


def uninstall():
    if not ask("Remove HiveDeck from this PC?"):
        raise Problem("Nothing was changed.")
    # The board first: reaching it may need the USB rule
    if ask("Remove it from the board too? (The board must be plugged in.)"):
        clean_board()
    remove_config = CONFIG.exists() and ask("Delete your settings and presets?")

    step("Removing HiveDeck from this PC")
    run("systemctl", "--user", "disable", "--now", "hivedeck", check=False)
    UNIT.unlink(missing_ok=True)
    run("systemctl", "--user", "daemon-reload")
    if RULE.exists():
        print("Please enter your password in the window that opens.")
        as_root(f"rm -f {RULE}\nudevadm control --reload")
    for menu in MENUS:
        menu.unlink(missing_ok=True)
    shutil.rmtree(APP, ignore_errors=True)
    if FONTS.exists():
        shutil.rmtree(FONTS, ignore_errors=True)
        run("fc-cache", "-f", check=False)
    if remove_config:
        shutil.rmtree(CONFIG, ignore_errors=True)
    print("\nHiveDeck is removed. The Fedora packages were left installed, because")
    print("other programs may use them.")


# --- Board ---


def find_drive(label):
    """Device of the USB drive with this label, or None."""
    output = run("lsblk", "-Jpo", "NAME,LABEL,TRAN,TYPE").stdout
    for disk in json.loads(output)["blockdevices"]:
        if disk.get("tran") != "usb":
            continue
        for device in [disk, *disk.get("children", [])]:
            if device.get("label") == label:
                return device["name"]
    return None


def mount(device):
    def where():
        return run("findmnt", "-nfo", "TARGET", device, check=False).stdout.strip()

    time.sleep(2)  # the desktop may be mounting it already
    if not where():
        run("udisksctl", "mount", "-b", device, "--no-user-interaction", check=False)
    if not where():
        raise Problem(f"Could not open the drive {device}.")
    return Path(where())


def unmount(device):
    os.sync()
    run("udisksctl", "unmount", "-b", device, "--no-user-interaction", check=False)


def flash_circuitpython(device):
    step("Installing CircuitPython on the board")
    drive = mount(device)
    info = drive / "INFO_UF2.TXT"
    if not info.exists() or "RPI-RP2" not in info.read_text():
        raise Problem("This drive is not an RP2040 board in BOOTSEL mode.")
    print("Downloading ...")
    with urllib.request.urlopen(UF2_URL, timeout=60) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != UF2_SHA256:
        raise Problem("The CircuitPython download is damaged; please try again.")
    print("Copying ... (the board restarts by itself)")
    try:
        with open(drive / "circuitpython.uf2", "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
    except OSError:
        pass  # the board disappears as soon as it has everything
    wait_for(lambda: find_drive("CIRCUITPY"), 60, "The board did not restart.")


def wait_for(check, seconds, error):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = check()
        if result:
            return result
        time.sleep(0.5)
    raise Problem(error)


def wait_for_board():
    """Wait for CIRCUITPY or RPI-RP2; returns (label, device)."""
    told = asked = False
    while True:
        for label in ("RPI-RP2", "CIRCUITPY"):
            device = find_drive(label)
            if device:
                return label, device
        if hivedeck_port() and not asked:
            # A HiveDeck that hides its drive: ask for it once
            asked = True
            print("Opening the board ...")
            if console("import microcontroller", "microcontroller.nvm[0] = 0x55",
                       "microcontroller.reset()"):
                try:
                    wait_for(lambda: find_drive("CIRCUITPY"), 20, "")
                    continue
                except Problem:
                    pass
            print("Unplug the board, and hold play/pause while plugging it in again.")
        elif not told and not asked:
            print("Plug in the board now. If nothing happens, unplug it and hold its")
            print("BOOTSEL button while plugging it in again. (Ctrl+C to cancel)")
            told = True
        time.sleep(1)


def copy_firmware(device):
    """Returns True if anything changed."""
    drive = mount(device)
    boot_out = (drive / "boot_out.txt").read_text()
    if "Board ID:raspberry_pi_pico\n" not in boot_out:
        raise Problem("This CircuitPython board is not a Raspberry Pi Pico.")
    if f"CircuitPython {CIRCUITPYTHON}" not in boot_out:
        raise Problem(
            "The board has a different CircuitPython version. Unplug it, hold BOOTSEL\n"
            "while plugging it in again, and start the installer once more."
        )
    code = drive / "code.py"
    old = code.read_text(errors="replace") if code.exists() else ""
    if old.strip() and "HiveDeck" not in old and "Hello World" not in old:
        answer = input("This board has another program on it. Replace it? [y/N] ")
        if answer.strip().lower() != "y":
            raise Problem("Board left unchanged.")
    source = HERE / "firmware"
    changed = False
    # code.py last: saving it restarts the board
    files = sorted(
        (f for f in source.rglob("*") if f.is_file() and "__pycache__" not in f.parts),
        key=lambda f: f.name == "code.py",
    )
    for file in files:
        target = drive / file.relative_to(source)
        if target.exists() and target.read_bytes() == file.read_bytes():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, target)
        changed = True
    unmount(device)
    return changed


def read_console(fd, seconds):
    """Collect what the board prints; the board stalls if nobody reads it."""
    output = b""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if select.select([fd], [], [], 0.1)[0]:
            try:
                chunk = os.read(fd, 4096)
            except BlockingIOError:
                continue
            except OSError:
                break  # the board has restarted
            if not chunk:
                break
            output += chunk
    return output


def remove_firmware(drive):
    """Delete HiveDeck's files from the drive, and nothing else."""
    source = HERE / "firmware"
    for file in source.rglob("*"):
        target = drive / file.relative_to(source)
        if not file.is_file() or not target.is_file():
            continue
        data = target.read_bytes()
        # Programs by name in the text (any version); libraries only if unchanged
        ours = b"HiveDeck" in data if target.suffix == ".py" else data == file.read_bytes()
        if ours:
            target.unlink()
            print("Deleted", target.relative_to(drive))
    for folder in (drive / "lib/adafruit_display_text", drive / "lib"):
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()


def clean_board():
    step("Removing HiveDeck from the board")
    label, device = wait_for_board()
    if label != "CIRCUITPY":
        raise Problem("The board is in BOOTSEL mode. Plug it in without holding BOOTSEL.")
    drive = mount(device)
    boot_out = drive / "boot_out.txt"
    if not boot_out.exists() or "Board ID:raspberry_pi_pico\n" not in boot_out.read_text():
        raise Problem("This board is not a Raspberry Pi Pico.")
    remove_firmware(drive)
    unmount(device)
    print("Restarting the board ...")
    reset_board()
    time.sleep(3)
    wait_for(lambda: find_drive("CIRCUITPY") and not hivedeck_port(), 60,
             "The board did not come back. Please replug it.")
    print("The board is now a plain CircuitPython board.")


def console(*lines):
    """Run Python lines on the board over its console port. True if that worked."""
    ports = glob.glob("/dev/serial/by-id/usb-HiveDeck_*-if00")
    ports += glob.glob("/dev/serial/by-id/usb-Raspberry_Pi_Pico_*-if00")
    try:
        if len(ports) != 1:
            return False
        fd = os.open(ports[0], os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            tty.setraw(fd)
            # Stop the program, enter the REPL, and wait for its prompt each time
            for text in ("\x03", "\x03", "\r", *(line + "\r" for line in lines[:-1])):
                os.write(fd, text.encode())
                output = read_console(fd, 1.5)
            if not output.rstrip().endswith(b">>>"):
                return False
            os.write(fd, (lines[-1] + "\r").encode())
            read_console(fd, 1.5)
        finally:
            os.close(fd)
    except OSError:
        return False
    return True


def reset_board():
    """Hard reset, because boot.py only runs at power-up."""
    if not console("import microcontroller", "microcontroller.reset()"):
        print("Please unplug the board and plug it in again.")


def hivedeck_port():
    return glob.glob("/dev/serial/by-id/usb-HiveDeck_HiveDeck_*-if02")


def install_board():
    step("Board")
    label, device = wait_for_board()
    if label == "RPI-RP2":
        flash_circuitpython(device)
        step("HiveDeck firmware")
        device = find_drive("CIRCUITPY")
    print("Firmware updated." if copy_firmware(device) else "Already up to date.")
    print("Restarting the board ...")
    reset_board()
    time.sleep(3)  # let the old ports disappear first
    wait_for(lambda: hivedeck_port() and not find_drive("CIRCUITPY"), 60,
             "The board did not come back. Please replug it\n"
             "and start the installer again.")


def check_link():
    step("Checking that the PC and the board talk to each other")

    def connected():
        # Only the log of the service run that is active now
        run_id = run("systemctl", "--user", "show", "-P", "InvocationID",
                     "hivedeck").stdout.strip()
        log = run("journalctl", "--user", f"_SYSTEMD_INVOCATION_ID={run_id}",
                  "-o", "cat", "--no-pager").stdout
        states = [line for line in log.splitlines() if line.startswith("Board ")]
        return states and states[-1].startswith("Board connected")

    wait_for(connected, 20, "The service did not connect to the board. Its log:\n"
             "journalctl --user -u hivedeck")


def main():
    if os.geteuid() == 0:
        raise Problem("Please run this as your normal user, without sudo.")
    option = sys.argv[1] if len(sys.argv) == 2 else ""
    if len(sys.argv) > 2 or option not in ("", "--board", "--uninstall"):
        raise Problem(__doc__)
    if option == "--uninstall":
        uninstall()
        return
    if not option:
        if not shutil.which("dnf"):
            raise Problem("This installer only supports Fedora.")
        install_system()
        install_daemon()
    install_board()
    if not option:
        check_link()
    print("\nHiveDeck is ready. From now on, just plug it in.")


if __name__ == "__main__":
    # The desktop launcher passes --pause to keep its window open at the end
    pause = "--pause" in sys.argv
    if pause:
        sys.argv.remove("--pause")
    error = None
    try:
        main()
    except Problem as problem:
        error = f"\n{problem}"
    except KeyboardInterrupt:
        error = "\nCancelled."
    except Exception as problem:  # e.g. no network, drive removed while copying
        error = f"\nSomething went wrong: {problem!r}"
    if error:
        print(error)
    if pause:
        input("\nPress Enter to close.")
    sys.exit(1 if error else 0)
