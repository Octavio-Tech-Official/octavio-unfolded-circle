# Octavio for Unfolded Circle Remote

Integration driver for the Unfolded Circle Remote Two and Remote 3: control
the Octavio Bridge and StreamG2 over the local network, with live state.

## Entities

| Entity | Bridge | StreamG2 |
|---|---|---|
| Media player: power, volume, mute, play/pause, next/previous, now playing | ✓ | ✓ |
| Media player: input and preset (sound mode) | ✓ | |
| Switches: spatial mode, night mode, loudness, room calibration | ✓ | |
| Select: preset | ✓ | |
| Buttons: one per preset, named as in the Octavio app | ✓ | |
| Numbers: maximum volume, volume on startup; switch: keep previous volume | ✓ | ✓ |
| Selects: preset at startup, preset per input | ✓ | |
| Sensor: optical input format | ✓ | |
| Select: spatial algorithm (IRCAM or THX), where THX is available | ✓ | |

Settings appear only when the product's service offers them (API 1.1, spatial
algorithm API 1.3). Number entities need Remote firmware 2.13.0 or later.

The media player also offers simple commands for the remote's physical
buttons: `PRESET_1`, `PRESET_2`, `PRESET_3`, `SPATIAL_TOGGLE`,
`NIGHT_MODE_TOGGLE`, `LOUDNESS_TOGGLE` (Bridge).

## Requirements

- An Octavio Bridge or StreamG2 with the IP control service (API 1.1 or later).
- Remote firmware 1.9.0 or later for custom drivers.

## Installation

1. Download `uc-intg-octavio-<version>-aarch64.tar.gz` from the releases.
2. In the Remote web configurator: **Integrations → Add new → Install custom**,
   then choose the file.
3. Start the setup. Leave the address empty to search the network, or enter
   the product's IP address. A password is only needed if the installer enabled
   one on the product.

## Development

```sh
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python -r requirements.txt
cd intg-octavio
UC_CONFIG_HOME=../config UC_INTEGRATION_HTTP_PORT=9090 ../.venv/bin/python driver.py
```

Test with the [core simulator](https://github.com/unfoldedcircle/core-simulator):
register the driver as an external driver at `ws://host.docker.internal:9090`.

Build the Remote archive (Docker, aarch64): `./build.sh`.

The IP control protocol is documented in
[PROTOCOL.md](https://github.com/Octavio-Tech-Official/octavio-pro-drivers/blob/main/PROTOCOL.md).

## License

MIT
