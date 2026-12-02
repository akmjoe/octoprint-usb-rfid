# OctoPrint USB RFID

Tap an NFC tag on a USB reader to select the active [Spoolman](https://github.com/Donkie/Spoolman) spool in OctoPrint.

The plugin works with the [OctoPrint-Spoolman](https://plugins.octoprint.org/plugins/Spoolman/) plugin. When you tap a spool's tag on the reader, the plugin finds the matching spool in Spoolman and selects it, as if you had picked it in OctoPrint-Spoolman's sidebar. Filament usage is then tracked against that spool. The reader connects over USB, so no GPIO, SPI or I2C pins are needed.

If you tap a tag that isn't linked to a spool yet, a dialog lets you choose a spool to link it to and selects that spool. No copying of serial numbers is needed.

## Requirements

- **OctoPrint 1.11 or 2.x.** Tested with OctoPrint 2.0.2.
- **The [OctoPrint-Spoolman](https://plugins.octoprint.org/plugins/Spoolman/) plugin**, with its Spoolman URL set.
- **Spoolman 0.27 or newer** is recommended, because it can link tags to spools. Older versions work with tags that store the spool ID, or through the UID extra field; see [How a tag is matched to a spool](#how-a-tag-is-matched-to-a-spool).
- **A USB NFC reader** (see [Hardware](#hardware)) and **NTAG213 / 215 / 216 tags.**

## Hardware

Pick one reader:

| Reader | Rough cost | Notes |
|--------|-----------|-------|
| **ACR122U** USB NFC reader (or a clone) | $15–45 | No wiring, but needs a few system packages installed over SSH. See [ACR122U setup](#acr122u-setup). The ACR1252U also works. |
| **PN532 module + USB serial adapter** | $8–12 | The cheapest option, and needs no SSH setup on OctoPi. Needs 4 wires; see [PN532 wiring](#pn532-wiring). |

For tags, use NTAG213 (144 bytes is plenty), NTAG215 or NTAG216 stickers or coins. Avoid "keyboard" USB RFID readers and anything marked 125kHz.

## Installation

1. In OctoPrint, open **Settings → Plugin Manager → Get More**.
2. Under **...from URL**, enter the following address and click **Install**:

   ```
   https://github.com/akmjoe/octoprint-usb-rfid/archive/master.zip
   ```

3. Restart OctoPrint when asked.
4. Do the setup for your reader: [PN532 setup](#pn532-setup) or [ACR122U setup](#acr122u-setup).
5. Open **Settings → USB RFID**, choose the reader type, and check that the status shows **Connected**.

### PN532 setup

1. Wire the module to the adapter as shown in [PN532 wiring](#pn532-wiring), and plug the adapter into the printer's host computer.
2. In **Settings → USB RFID**, set **Reader type** to *PN532 on a USB serial adapter*.
3. Under **Serial adapter**, choose the adapter, then click **Save**.
   - Pick a name under `/dev/serial/by-id/` if one is listed. Those names stay the same after a reboot, even if `ttyUSB` numbers change.
   - The printer's own port is marked *(printer - do not use)*, and the plugin refuses to open it.

**Permissions:** the user OctoPrint runs as needs access to serial ports. On OctoPi, the `pi` user already has it, because the printer connection needs it too. On other systems, run `sudo usermod -aG dialout <octoprint user>` and restart.

**Printer port detection:** the plugin adds the adapter's port to OctoPrint's list of serial ports to skip. That stops OctoPrint's **AUTO** port detection from trying to talk to the NFC reader as if it were a printer. The entry is removed again if you switch to another reader.

### ACR122U setup

The ACR122U uses the Linux smart-card service, which a plugin can't install by itself. Connect to the OctoPrint host over SSH and run:

```bash
# Smart-card service, reader driver and build tools for pyscard
sudo apt update
sudo apt install pcscd libccid pcsc-tools swig libpcsclite-dev python3-dev

# Stop the kernel's own NFC driver from claiming the reader
sudo tee /etc/modprobe.d/blacklist-nfc.conf <<'EOF'
blacklist pn533_usb
blacklist pn533
blacklist nfc
EOF
sudo modprobe -r pn533_usb pn533 nfc; sudo systemctl enable --now pcscd

# Install pyscard into OctoPrint's Python environment
# (on OctoPi this is ~/oprint; elsewhere use the venv OctoPrint runs from)
~/oprint/bin/pip install pyscard
```

Then restart OctoPrint, plug in the reader, and run `pcsc_scan` to check that Linux sees it. Press Ctrl+C to exit.

## Usage

- **Tap a tag:** the spool is selected for the configured tool, and a notification shows which spool it was. OctoPrint-Spoolman's sidebar updates straight away.
- **Unknown tag:** a dialog asks which spool to link the tag to. Choosing one links the tag in Spoolman and selects the spool. The link is stored in Spoolman, so it also works from Spoolman's own web UI and other clients. On Spoolman older than 0.27, the tag's UID is added to the spool's [UID extra field](#how-a-tag-is-matched-to-a-spool) instead.
- **Several tools:** set **Assign to** to *Ask each time*, and a dialog asks which tool the spool is loaded in. You can also set a fixed tool.
- **While printing:** by default, taps are ignored during a print. OctoPrint-Spoolman records filament usage against the selected spool when the print pauses or ends, so changing the spool mid-print would charge the new spool with filament that was already used. Pause the print first (for example, for a filament change), then tap.

- **A beep on each tap:** the plugin can send G-code to the printer after each tap, for example `M300` to sound the printer's beeper. See [Feedback](#feedback).

Linking and selecting spools needs OctoPrint's *Control* permission. Other users only see a notification.

## Feedback

In **Settings → USB RFID → Feedback**, enter G-code to send to the printer after a tap. Each box can hold several commands, one per line, and an empty box sends nothing.

| Box | Sent when | Example |
|-----|-----------|---------|
| Spool set | A spool is selected: by a tap, or from the plugin's link or tool dialog | `M300 S1500 P150` |
| Unknown tag | A tapped tag isn't linked to any spool | `M300 S400 P300` |
| Error | Anything the plugin shows as an error, including a tap ignored while printing | `M300 S300 P120`<br>`G4 P80`<br>`M300 S300 P120` |

`M300 S<frequency> P<milliseconds>` sounds the printer's beeper. Use **Test** next to a box to send its G-code straight away, before saving.

- **Whether `M300` works depends on the printer.** Marlin supports it when the printer has a beeper, which most printers with an LCD do. Prusa firmware supports it too. Klipper needs an `M300` macro in its config. If the firmware doesn't support it, the printer ignores the command or reports an unknown command, and nothing else is affected.
- **Other G-code works too,** for example `M117 Spool set` to show a message on the printer's screen.
- **Nothing is sent while the printer is disconnected.**
- **During a print,** the G-code is queued behind the moves already sent, so a beep may come a moment late.

## How a tag is matched to a spool

When a tag is tapped, the plugin tries these in order and uses the first match:

1. **A spool ID stored on the tag.** This can be an NDEF URI or Text record with a Spoolman label link (`web+spoolman:s-<id>` or `.../spool/show/<id>`) or a bare number, or an NDEF JSON record (for example OpenSpool format) with `spool_id` or `spoolman_id`.
2. **Spoolman's tag links** (Spoolman 0.27 or newer). The tag's serial number (UID) is looked up in Spoolman. Each tap is also reported to Spoolman as a scan, so a Spoolman browser window paired with this reader (named `octoprint-<hostname>`) sees it.
3. **A spool extra field holding the UID** (default name `nfc_uid`). This is for older Spoolman versions, and is the same field [klipper-usb-nfc](https://github.com/akmjoe/klipper-usb-nfc) uses, so tags work on both setups. The field name is a setting, so you can use a field that already holds your UIDs, such as `card_uids`. One spool can have several tags: separate the UIDs with commas, semicolons or new lines, or enter a JSON list like `["04A1B2C3D4E580", "04F6A7B8C9D0E1"]`. Colons, spaces and dashes inside a UID are ignored, and upper or lower case both work. When Spoolman is older than 0.27, or *Use Spoolman's tag links* is off, linking a tag from the unknown-tag dialog adds its UID to this field, keeping any UIDs already there. The field has to exist in Spoolman (**Settings → Extra Fields → Spool**, type **Text**).

## Settings

| Setting | Default | Description |
|---------|---------|-------------|
| Enable the reader | on | Turns the reader off without uninstalling the plugin |
| Reader type | ACR122U | *ACR122U / other PC/SC USB reader* or *PN532 on a USB serial adapter* |
| Reader name filter | empty | **ACR122U only.** Use the reader whose name contains this text. Empty means the first reader found. |
| Keep the reader beep | off | **ACR122U only.** The beep is silenced by default. |
| Serial adapter | none | **PN532 only.** The adapter's device path. |
| Assign to | Tool 0 | The tool to assign the spool to, or *Ask each time* on printers with more than one extruder |
| Ignore tags while printing | on | See [Usage](#usage) |
| Use Spoolman's tag links | on | Look up and link tags with Spoolman 0.27+'s tag API |
| UID extra field | `nfc_uid` | Key of the spool extra field holding the tag UIDs, for example `card_uids`. Several UIDs can be listed. Leave empty to turn off. |
| Feedback: Spool set, Unknown tag, Error | empty | G-code sent to the printer after a tap. See [Feedback](#feedback). |

## PN532 wiring

**Parts**
- A PN532 module. The common red "PN532 NFC RFID Module V3" with DIP switches is fine.
- A USB serial adapter with a **CP2102** or **CH340** chip. A CP2102 is preferred, because it has a serial number and so gets a stable `/dev/serial/by-id/` name.
- 4 female-to-female jumper wires.

**1. Set the DIP switches to HSU (UART) mode: both OFF.**

| Mode | SW1 (or "1") | SW2 (or "2") |
|------|------|------|
| **HSU / UART (use this)** | **OFF** | **OFF** |
| I2C | ON | OFF |
| SPI | OFF | ON |

**2. Wire the module to the adapter.** In UART mode, the module's SDA and SCL pins act as TXD and RXD. Many boards print both names.

```
 PN532 module            USB serial adapter
 ────────────            ──────────────────
 GND          ───────────  GND
 VCC          ───────────  5V
 SDA / TXD    ───────────  RXD
 SCL / RXD    ───────────  TXD
```

- **TX and RX cross over:** the module's TXD goes to the adapter's RXD, and the module's RXD goes to the adapter's TXD.
- **Power the module from the adapter's 5V pin.** The module has its own regulator, and the antenna draws more current than most adapters' 3.3V pin can supply.
- **If the adapter has a 3.3V/5V logic jumper, set it to 3.3V.**

**3. Place the module.** Mount it with the antenna (the printed coil) facing where you will tap tags, within about 3 cm. Keep it at least a few cm away from large metal surfaces, which shorten the read range.

## Troubleshooting

The plugin logs to `octoprint.log` under `octoprint.plugins.usb_rfid`. The reader's current status and the last tag read are shown at the top of **Settings → USB RFID**.

**"The OctoPrint-Spoolman plugin is not installed or is disabled"**
Install OctoPrint-Spoolman from the Plugin Manager and set its Spoolman URL.

**"Could not look up tag …: cannot reach Spoolman"**
Check the Spoolman URL in OctoPrint-Spoolman's settings. This plugin uses the same URL, certificate and API key settings.

**ACR122U: "pyscard is not installed"**
Do the [ACR122U setup](#acr122u-setup) steps, then restart OctoPrint.

**ACR122U: "PC/SC service not available", or no reader found**
- Check that the smart-card service is running: `systemctl status pcscd`.
- Check that the kernel NFC modules are not loaded: `lsmod | grep pn533` should print nothing. If it does, run `sudo modprobe -r pn533_usb pn533 nfc`, then replug the reader.

**PN532: "could not open PN532 … Connection timed out"**
- Check the DIP switches: both must be OFF for UART mode. Unplug the adapter, change the switches, and plug it back in, because the module only reads them at power-up.
- Check the wiring: TX and RX must be crossed, and VCC must be on 5V.
- Make sure the right adapter is selected.

**PN532: permission denied**
Add OctoPrint's user to the `dialout` group (see [PN532 setup](#pn532-setup)), then restart OctoPrint.

**PN532: a CH340 adapter disappears after plugging in (Ubuntu)**
The `brltty` braille-display service claims CH340 adapters. Check with `sudo dmesg | grep -i brltty`, and remove it with `sudo apt remove brltty`.

**"Tag … is linked to filament #N in Spoolman, not to a spool"**
In Spoolman, the tag identifies a filament type rather than a specific spool. Link it to a spool instead.

## How it works

- **Reading tags:** a background thread reads the tag with `pyscard` (ACR122U) or `nfcpy` (PN532).
- **Finding the spool:** the plugin talks to Spoolman's REST API, using the connection settings from OctoPrint-Spoolman.
- **Selecting the spool:** the plugin sets the spool the same way OctoPrint-Spoolman's own spool selector does. It updates that plugin's `selectedSpoolIds` setting and fires its `plugin_Spoolman_spool_selected` event, then the browser reloads the settings and refreshes the Spoolman sidebar.

This relies on OctoPrint-Spoolman's internals, which were checked against version 1.4.0. If a future version changes them, this plugin may need an update.

## Updates

OctoPrint's Software Update plugin checks this repository's GitHub releases. To publish an update, bump `version` in `pyproject.toml`, then create a GitHub release with a matching tag, for example `0.1.1`.

## Development

```bash
git clone https://github.com/akmjoe/octoprint-usb-rfid.git
cd octoprint-usb-rfid
<path to OctoPrint venv>/bin/pip install -e ".[pcsc]"   # drop [pcsc] if you only use a PN532
```

## Authors

* **Joe Rothrock** - *Initial work* - [akmjoe](https://github.com/akmjoe)

## License

This project is licensed under the GPL v3 License. See the [LICENSE](LICENSE) file for details.
