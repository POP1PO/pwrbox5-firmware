# PwrBox5 for Windows and N.I.N.A.

[Español](README.md) · **English**

Revised firmware (v5.1.1) for the **PwrBox5** power box with a Teensy LC, and
**PwrBox5 Control Center**: a Windows program with an ASCOM Alpaca driver for N.I.N.A. and a web
control panel.

## Credits

> **The PwrBox5 is designed by [David Allmon](https://davidallmon.com).**
> Hardware, schematic, PCB (KiCad files) and original firmware v5.0.3:
> **https://davidallmon.com/projects/pwrbox/pwrbox5**
>
> This repository is published **with David Allmon's permission**. Thank you, Dave, for sharing
> the project and for your help.

- **Original PwrBox5 design (hardware and firmware 5.0.3):** David Allmon —
  [davidallmon.com](https://davidallmon.com)
- **Firmware 5.1.1, Windows port, Alpaca driver, web panel and web uploader:**
  Roberto Ferrando ([POP1PO](https://github.com/POP1PO))

To build the box (bill of materials, PCB, schematic and assembly), always refer to
[David Allmon's project page](https://davidallmon.com/projects/pwrbox/pwrbox5). This repository
only contains the software.

---

## What's in this repository

| File | What it is |
|------|------------|
| `pwrctl_teensy/pwrctl_teensy.ino` | Firmware 5.1.1 for the Teensy LC (compatible with the original protocol). |
| `programador_teensy.html` | Web uploader (published at [pop1po.github.io/pwrbox5-firmware](https://pop1po.github.io/pwrbox5-firmware/)): flashes the Teensy from Chrome or Edge, no Arduino IDE needed. |
| `pwrbox5_alpaca.py` + `pwrbox5_panel.html` | PwrBox5 Control Center: Alpaca driver and web panel. |
| `iniciar_pwrbox5.bat` | Starts the driver with Python (for development). |
| `.github/workflows/` | Automatic build of the firmware (`.hex`) and the program (`.exe`). |

## What you need

- An assembled **PwrBox5** with its **Teensy LC** (see David Allmon's page).
- A **12 V** power supply for the box.
- A **Windows 10 or 11 PC** connected to the Teensy over USB.
- **N.I.N.A.** (optional) to control the outputs from your sequences.

No Python or Arduino IDE installation needed.

## 1. Flash firmware 5.1.1

**From the browser, nothing to install:**

1. Connect the Teensy over USB and close PwrBox5 Control Center and N.I.N.A.
2. Open **https://pop1po.github.io/pwrbox5-firmware/** in **Chrome or Edge** (on the PC).
3. The latest firmware is already loaded: click **"Enter programming mode"** and then **"Program
   the Teensy"**, choosing the Teensy in the list that appears. (The page is in English if your
   browser is; otherwise choose English at the top right.)

The page updates itself with every new firmware version.

Other ways: download the `.hex` from **[Releases](../../releases)** (`firmware-ultimo` release) and
load it on that same page or in `programador_teensy.html`; or build it with Arduino IDE +
Teensyduino, choosing the **Teensy LC** board.

## 2. Install PwrBox5 Control Center

1. In **[Releases](../../releases)**, download `PwrBox5ControlCenter.exe` (release
   `control-center-ultimo`).
2. **Double-click** it: it installs itself in `%LOCALAPPDATA%\Programs\PwrBox5`, adds itself to
   Windows startup and keeps running in the background, with no windows.
3. When you open N.I.N.A., the PwrBox5 is already listed under **Equipment › Switch › PwrBox5
   (Alpaca)**.
4. Open the web panel from the Start menu ("PwrBox5 Control Center") or at
   `http://localhost:11111/` (also from a phone or tablet on the same network).

> The `.exe` is not signed, so Windows SmartScreen may warn you the first time: click
> **More info › Run anyway**.

**Update:** open the new `.exe` the same way; your settings are kept.
**Uninstall:** panel › Settings › Uninstall.

## What the panel does

- Input voltage, current per output, amp-hours, temperature.
- Switch each output on or off, with custom names and automatic power-on at start-up.
- Voltage and current charts (up to 12 h), event log and low-voltage warning.
- Red night mode and two languages: Spanish (default) and English.
- Works at the same time as N.I.N.A.

## Firmware 5.1.1 changes from the original 5.0.3

The protocol remains compatible.

- EEPROM: signature check, so an empty EEPROM no longer switches on all 8 ports at boot;
  last-copy search tolerant to sequence-number overflow; library initialisation added.
- `ERA#` also clears the options held in RAM.
- Timers immune to `millis()` overflow (49.7 days).
- `PAH#` now replies and can set the accumulator.
- `PWR`/`PWA` reject channel 8 (measurement only) and accept 0/1, ON/OFF, TRUE/FALSE.
- Non-blocking serial reading with no buffer overflow; `\r` is ignored.
- Current: 16-sample hardware averaging, automatic zero-offset correction learned while a port is
  off, and ports that are off report 0 A (`ADC?` still returns the raw value).
- With no 12 V at the input (below 6 V) all currents read 0.
- Amp-hours integrated using the real elapsed time.
- Uptime no longer limited to 255 hours.
- No need to edit `boards.txt` any more: decimals are formatted without `printf("%f")`.
- New `ALL?` command that returns every measurement in a single line.
- Builds with the current Teensy toolchain (GCC 15).

## Hardware note: always-on 12 V output

Without a Raspberry Pi the power converter module (U10) isn't needed, as David Allmon points out.
In this build its footprint is used as an **always-on 12 V output** for the PC: U10's `IN` is
soldered to ground, and the output is taken from pins 1 (+VIN) and 2 (−VIN) of the U11 footprint.
Channel 8 measures its current (in Settings, "Zero" with that output unloaded). This is optional.

## Security

The panel has no password: use it only on your home network.

## Licence

**Creative Commons Attribution-NonCommercial 4.0 International (CC BY-NC 4.0)**: you may use, copy
and modify this software, crediting its authors (David Allmon for the original design and Roberto
Ferrando for this version), **for non-commercial purposes only**. See [LICENSE](LICENSE).

The PwrBox5 hardware design belongs to David Allmon; see his page for its terms of use.
