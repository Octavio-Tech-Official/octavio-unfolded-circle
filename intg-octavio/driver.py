"""Unfolded Circle Remote integration driver for Octavio Bridge and StreamG2."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import asdict
from typing import Any

import ucapi
from ucapi import button, media_player, number, select, sensor, switch
from ucapi.media_player import Attributes as MA
from ucapi.media_player import Commands as MC
from ucapi.media_player import Features as MF
from ucapi.media_player import States as MS

from octavio import (
    DEFAULT_PORT,
    MODELS,
    DeviceConfig,
    OctavioDevice,
    OctavioError,
    device_id,
    discover,
    fetch_info,
)

_LOG = logging.getLogger("driver")

loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)
api = ucapi.IntegrationAPI(loop)

devices: dict[str, OctavioDevice] = {}
CONFIG_FILE = "octavio_devices.json"

PRESET_IDS = ("1", "2", "3")
PRESET_CUSTOM = "custom"
STREAM = "stream"
SWITCHES = {
    "spatial": {"en": "Spatial mode", "fr": "Mode spatial"},
    "night": {"en": "Night mode", "fr": "Mode nuit"},
    "loudness": {"en": "Loudness", "fr": "Loudness"},
    "room_eq": {"en": "Room calibration", "fr": "Calibration acoustique"},
}
# Source lists and sound modes are plain strings for the Remote: they follow the
# language set on the Remote (read at each connection), English otherwise.
language = "en"
MODIFIED_LABELS = {
    "de": "Geänderte Einstellungen",
    "en": "Modified settings",
    "es": "Ajustes modificados",
    "fr": "Réglages modifiés",
    "it": "Impostazioni modificate",
    "nl": "Gewijzigde instellingen",
    "pl": "Zmienione ustawienia",
    "pt": "Definições alteradas",
}
SOURCE_LABELS = {
    "spdif": {
        "de": "Optisch",
        "en": "Optical",
        "es": "Óptica",
        "fr": "Optique",
        "it": "Ottica",
        "nl": "Optisch",
        "pl": "Optyczne",
        "pt": "Óptica",
    },
    "aux1": {"en": "RCA 1"},
    "aux2": {"en": "RCA 2"},
    "usbc": {"en": "USB-C"},
    STREAM: {"en": "Streaming"},
}
NONE_LABELS = {
    "de": "Keins",
    "en": "None",
    "es": "Ninguno",
    "fr": "Aucun",
    "it": "Nessuno",
    "nl": "Geen",
    "pl": "Brak",
    "pt": "Nenhum",
}
PRESET_NONE = "none"
# Preset at power-up and per input (Bridge): "none" or a preset.
PRESET_SETTINGS = {
    "boot_preset": {"en": "Preset at startup", "fr": "Preset au démarrage"},
    "auto_preset_spdif": {"en": "Preset for Optical", "fr": "Preset pour Optique"},
    "auto_preset_aux1": {"en": "Preset for RCA 1", "fr": "Preset pour RCA 1"},
    "auto_preset_aux2": {"en": "Preset for RCA 2", "fr": "Preset pour RCA 2"},
    "auto_preset_usbc": {"en": "Preset for USB-C", "fr": "Preset pour USB-C"},
    "auto_preset_stream": {"en": "Preset for Streaming", "fr": "Preset pour Streaming"},
}
SPATIAL_ALGORITHM = "spatial_algorithm"
ALGORITHMS = {"ircam": "StereoToSpatial by IRCAM", "thx": "THX Spatial Audio"}
VOLUME_NUMBERS = {
    "max_volume": {"en": "Maximum volume", "fr": "Volume maximum"},
    "power_on_volume": {"en": "Volume on startup", "fr": "Volume au démarrage"},
}
KEEP_VOLUME = "power_on_volume_last"
DEFAULT_POWER_ON_VOLUME = 30
INPUT_FORMAT = "input_format"
INPUT_FORMATS = {
    "none": {"en": "No signal", "fr": "Aucun signal"},
    "pcm": {"en": "PCM"},
    "ac3": {"en": "AC-3 multichannel", "fr": "AC-3 multicanal"},
    "ac3_stereo": {"en": "AC-3 stereo", "fr": "AC-3 stéréo"},
}
# Free commands for the remote's physical buttons (media player "simple commands").
SIMPLE_COMMANDS = {
    "PRESET_1": ("preset", "1"),
    "PRESET_2": ("preset", "2"),
    "PRESET_3": ("preset", "3"),
    "SPATIAL_TOGGLE": ("spatial", "toggle"),
    "NIGHT_MODE_TOGGLE": ("night", "toggle"),
    "LOUDNESS_TOGGLE": ("loudness", "toggle"),
}


def _named(dev: DeviceConfig, label: dict[str, str]) -> dict[str, str]:
    return {lang: f"{dev.name} {text}" for lang, text in label.items()}


def _tr(labels: dict[str, str]) -> str:
    return labels.get(language, labels["en"])


def source_names(dev: OctavioDevice) -> dict[str, str]:
    """Input names by id, in the Remote's language; unknown ids keep the device name."""
    return {
        source_id: _tr(SOURCE_LABELS[source_id]) if source_id in SOURCE_LABELS else name
        for source_id, name in dev.source_names().items()
    }


def preset_choice(dev: OctavioDevice) -> tuple[list[str], str]:
    """Preset names, plus "modified settings" while no stored preset is active."""
    names = [dev.preset_name(p) for p in PRESET_IDS]
    preset = dev.state.get("preset")
    if preset == PRESET_CUSTOM:
        names.append(_tr(MODIFIED_LABELS))
        return names, names[-1]
    return names, dev.preset_name(preset) if preset in PRESET_IDS else ""


# --- Persistence -------------------------------------------------------------


def _config_path() -> str:
    return os.path.join(api.config_dir_path, CONFIG_FILE)


def load_configs() -> list[DeviceConfig]:
    try:
        with open(_config_path(), encoding="utf-8") as f:
            return [DeviceConfig(**d) for d in json.load(f)]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, TypeError) as err:
        _LOG.error("Cannot read %s: %s", _config_path(), err)
        return []


def save_configs() -> None:
    with open(_config_path(), "w", encoding="utf-8") as f:
        json.dump([asdict(d.config) for d in devices.values()], f, indent=2)


# --- Entities ----------------------------------------------------------------


def player_features(dev: OctavioDevice) -> list[MF]:
    features = [
        MF.ON_OFF, MF.TOGGLE, MF.VOLUME, MF.VOLUME_UP_DOWN, MF.MUTE_TOGGLE, MF.MUTE,
        MF.UNMUTE, MF.PLAY_PAUSE, MF.NEXT, MF.PREVIOUS, MF.MEDIA_TITLE, MF.MEDIA_ARTIST,
        MF.MEDIA_ALBUM, MF.MEDIA_IMAGE_URL,
    ]
    if dev.config.model == "bridge":
        features += [MF.SELECT_SOURCE, MF.SELECT_SOUND_MODE]
    return features


def player_attributes(dev: OctavioDevice) -> dict[str, Any]:
    s = dev.state
    if not dev.connected:
        return {MA.STATE: MS.UNAVAILABLE}
    if s.get("power") == "standby":
        state = MS.OFF
    else:
        state = {"playing": MS.PLAYING, "paused": MS.PAUSED}.get(s.get("playback"), MS.ON)
    attrs: dict[str, Any] = {
        MA.STATE: state,
        MA.VOLUME: s.get("volume") or 0,
        MA.MUTED: s.get("mute") == "on",
        MA.MEDIA_TITLE: s.get("media_title") or "",
        MA.MEDIA_ARTIST: s.get("media_artist") or "",
        MA.MEDIA_ALBUM: s.get("media_album") or "",
        MA.MEDIA_IMAGE_URL: s.get("media_artwork") or "",
    }
    if dev.has_key("source"):
        sources = source_names(dev)
        source = s.get("source")
        attrs[MA.SOURCE_LIST] = list(sources.values())
        attrs[MA.SOURCE] = (
            _tr(SOURCE_LABELS[STREAM]) if source == STREAM else sources.get(source, "")
        )
    if dev.has_key("preset"):
        attrs[MA.SOUND_MODE_LIST], attrs[MA.SOUND_MODE] = preset_choice(dev)
    return attrs


def switch_attributes(dev: OctavioDevice, key: str) -> dict[str, Any]:
    if not dev.connected or dev.state.get(key) is None:
        return {switch.Attributes.STATE: switch.States.UNAVAILABLE}
    on = dev.state.get(key) == "on"
    return {switch.Attributes.STATE: switch.States.ON if on else switch.States.OFF}


def preset_select_attributes(dev: OctavioDevice) -> dict[str, Any]:
    options, current = preset_choice(dev)
    return {
        select.Attributes.STATE: select.States.ON if dev.connected else select.States.UNAVAILABLE,
        select.Attributes.OPTIONS: options,
        select.Attributes.CURRENT_OPTION: current,
    }


def setting_options(dev: OctavioDevice, key: str) -> dict[str, str]:
    """Option label -> value written, for the preset settings and the spatial algorithm."""
    if key == SPATIAL_ALGORITHM:
        return {label: value for value, label in ALGORITHMS.items()}
    options = {_tr(NONE_LABELS): PRESET_NONE}
    options.update({dev.preset_name(p): p for p in PRESET_IDS})
    return options


def setting_select_attributes(dev: OctavioDevice, key: str) -> dict[str, Any]:
    options = setting_options(dev, key)
    labels = {value: label for label, value in options.items()}
    available = dev.connected and (
        key != SPATIAL_ALGORITHM or dev.state.get("thx_available") == "yes"
    )
    return {
        select.Attributes.STATE: select.States.ON if available else select.States.UNAVAILABLE,
        select.Attributes.OPTIONS: list(options),
        select.Attributes.CURRENT_OPTION: labels.get(dev.state.get(key), ""),
    }


def number_attributes(dev: OctavioDevice, key: str) -> dict[str, Any]:
    if not dev.connected:
        return {number.Attributes.STATE: number.States.UNAVAILABLE}
    value = dev.state.get(key)
    # power_on_volume also reads "last" or "limit": no fixed value then.
    return {
        number.Attributes.STATE: number.States.ON,
        number.Attributes.VALUE: value if isinstance(value, int) else None,
    }


def keep_volume_attributes(dev: OctavioDevice) -> dict[str, Any]:
    value = dev.state.get("power_on_volume")
    if not dev.connected or value is None:
        return {switch.Attributes.STATE: switch.States.UNAVAILABLE}
    return {switch.Attributes.STATE: switch.States.ON if value == "last" else switch.States.OFF}


def input_format_attributes(dev: OctavioDevice) -> dict[str, Any]:
    if not dev.connected:
        return {sensor.Attributes.STATE: sensor.States.UNAVAILABLE}
    value = dev.state.get(INPUT_FORMAT)
    if value not in INPUT_FORMATS:
        return {sensor.Attributes.STATE: sensor.States.UNKNOWN, sensor.Attributes.VALUE: ""}
    return {
        sensor.Attributes.STATE: sensor.States.ON,
        sensor.Attributes.VALUE: _tr(INPUT_FORMATS[value]),
    }


def entity_attributes(dev: OctavioDevice, entity_id: str) -> dict[str, Any] | None:
    kind = entity_id.split(".", 1)[1]
    if kind == "player":
        return player_attributes(dev)
    if kind == "preset":
        return preset_select_attributes(dev)
    if kind in SWITCHES:
        return switch_attributes(dev, kind)
    if kind in PRESET_SETTINGS or kind == SPATIAL_ALGORITHM:
        return setting_select_attributes(dev, kind)
    if kind in VOLUME_NUMBERS:
        return number_attributes(dev, kind)
    if kind == KEEP_VOLUME:
        return keep_volume_attributes(dev)
    if kind == INPUT_FORMAT:
        return input_format_attributes(dev)
    if kind.startswith("preset_"):
        state = button.States.AVAILABLE if dev.connected else button.States.UNAVAILABLE
        return {button.Attributes.STATE: state}
    return None


def build_entities(dev: OctavioDevice) -> list[ucapi.Entity]:
    cfg = dev.config
    entities: list[ucapi.Entity] = []
    options: dict[str, Any] = {}
    if cfg.model == "bridge":
        options[media_player.Options.SIMPLE_COMMANDS] = list(SIMPLE_COMMANDS)
    entities.append(
        media_player.MediaPlayer(
            f"{cfg.identifier}.player",
            cfg.name,
            player_features(dev),
            player_attributes(dev),
            device_class=media_player.DeviceClasses.RECEIVER,
            options=options,
            cmd_handler=player_command,
        )
    )
    entities += setting_entities(dev)
    if cfg.model != "bridge":
        return entities
    for key, label in SWITCHES.items():
        entities.append(
            switch.Switch(
                f"{cfg.identifier}.{key}",
                _named(cfg, label),
                [switch.Features.ON_OFF, switch.Features.TOGGLE],
                switch_attributes(dev, key),
                cmd_handler=switch_command,
            )
        )
    entities.append(
        select.Select(
            f"{cfg.identifier}.preset",
            _named(cfg, {"en": "Preset", "fr": "Preset"}),
            preset_select_attributes(dev),
            cmd_handler=select_command,
        )
    )
    entities += [preset_button(dev, preset) for preset in PRESET_IDS]
    return entities


def setting_entities(dev: OctavioDevice) -> list[ucapi.Entity]:
    """Settings offered only when the device service has their key (API 1.1+, 1.3)."""
    cfg = dev.config
    entities: list[ucapi.Entity] = []
    for key, label in VOLUME_NUMBERS.items():
        if dev.has_key(key):
            entities.append(
                number.Number(
                    f"{cfg.identifier}.{key}",
                    _named(cfg, label),
                    [number.Features.VALUE],
                    number_attributes(dev, key),
                    options={
                        number.Options.MIN: 0,
                        number.Options.MAX: 100,
                        number.Options.STEP: 1,
                        number.Options.DISPLAY_MODE: number.DisplayMode.SLIDER,
                    },
                    cmd_handler=number_command,
                )
            )
    if dev.has_key("power_on_volume"):
        entities.append(
            switch.Switch(
                f"{cfg.identifier}.{KEEP_VOLUME}",
                _named(cfg, {"en": "Keep previous volume", "fr": "Conserver le volume précédent"}),
                [switch.Features.ON_OFF, switch.Features.TOGGLE],
                keep_volume_attributes(dev),
                cmd_handler=keep_volume_command,
            )
        )
    if dev.has_key(INPUT_FORMAT):
        entities.append(
            sensor.Sensor(
                f"{cfg.identifier}.{INPUT_FORMAT}",
                _named(cfg, {"en": "Optical input format", "fr": "Format de l'entrée optique"}),
                [],
                input_format_attributes(dev),
                device_class=sensor.DeviceClasses.CUSTOM,
            )
        )
    selects = {key: label for key, label in PRESET_SETTINGS.items() if dev.has_key(key)}
    if dev.has_key(SPATIAL_ALGORITHM) and cfg.thx_seen:
        selects[SPATIAL_ALGORITHM] = {"en": "Spatial algorithm", "fr": "Algorithme spatial"}
    for key, label in selects.items():
        entities.append(
            select.Select(
                f"{cfg.identifier}.{key}",
                _named(cfg, label),
                setting_select_attributes(dev, key),
                cmd_handler=setting_select_command,
            )
        )
    return entities


def offer_entities(dev: OctavioDevice) -> None:
    """Make newly supported entities available to the Remote."""
    if devices.get(dev.config.identifier) is not dev:
        return
    for entity in build_entities(dev):
        if not api.available_entities.contains(entity.id):
            api.available_entities.add(entity, notify=True)


def preset_button(dev: OctavioDevice, preset: str) -> button.Button:
    return button.Button(
        f"{dev.config.identifier}.preset_{preset}",
        f"{dev.config.name} {dev.preset_name(preset)}",
        cmd_handler=button_command,
    )


def on_device_info(dev: OctavioDevice) -> None:
    """Info read again: keep keys and preset names, offer new entities, rename buttons."""
    cfg = dev.config
    keys = [k.get("key") for k in dev.info.get("keys", [])]
    names = cfg.preset_names
    if dev.has_key("preset"):
        names = {p: dev.preset_name(p) for p in PRESET_IDS}
    if keys == cfg.keys and names == cfg.preset_names:
        return
    renamed = names != cfg.preset_names
    cfg.keys, cfg.preset_names = keys, names
    if devices.get(cfg.identifier) is dev:
        save_configs()
    offer_entities(dev)
    if not renamed:
        return
    for preset in PRESET_IDS:
        entity = preset_button(dev, preset)
        if api.available_entities.contains(entity.id):
            # Also updates the configured entity and notifies the Remote (API >= 0.18).
            api.available_entities.update(entity)


def on_device_change(dev: OctavioDevice) -> None:
    if dev.state.get("thx_available") == "yes" and not dev.config.thx_seen:
        dev.config.thx_seen = True
        if devices.get(dev.config.identifier) is dev:
            save_configs()
        offer_entities(dev)
    for entity in api.configured_entities.get_all():
        entity_id = entity.get("entity_id", "")
        if entity_id.split(".", 1)[0] != dev.config.identifier:
            continue
        attrs = entity_attributes(dev, entity_id)
        if attrs is not None:
            api.configured_entities.update_attributes(entity_id, attrs)


# --- Commands ----------------------------------------------------------------


def _device_of(entity: ucapi.Entity) -> OctavioDevice | None:
    return devices.get(entity.id.split(".", 1)[0])


async def _send(dev: OctavioDevice, key: str, value: str | int) -> ucapi.StatusCodes:
    try:
        await dev.command(key, value)
    except OctavioError as err:
        _LOG.warning("%s %s %s: %s", dev.config.name, key, value, err)
        if "standby" in str(err):
            return ucapi.StatusCodes.CONFLICT
        if "unknown_key" in str(err):
            return ucapi.StatusCodes.NOT_IMPLEMENTED
        if "unavailable" in str(err):  # e.g. playback on a live input
            return ucapi.StatusCodes.SERVICE_UNAVAILABLE
        return ucapi.StatusCodes.SERVER_ERROR
    return ucapi.StatusCodes.OK


async def player_command(
    entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None, websocket: Any = None
) -> ucapi.StatusCodes:
    dev = _device_of(entity)
    if dev is None:
        return ucapi.StatusCodes.NOT_FOUND
    params = params or {}
    simple = {
        MC.ON: ("power", "on"),
        MC.OFF: ("power", "standby"),
        MC.TOGGLE: ("power", "toggle"),
        MC.VOLUME_UP: ("volume", "up"),
        MC.VOLUME_DOWN: ("volume", "down"),
        MC.MUTE_TOGGLE: ("mute", "toggle"),
        MC.MUTE: ("mute", "on"),
        MC.UNMUTE: ("mute", "off"),
        MC.PLAY_PAUSE: ("playback", "toggle"),
        MC.NEXT: ("playback", "next"),
        MC.PREVIOUS: ("playback", "previous"),
    }
    if cmd_id in simple:
        return await _send(dev, *simple[cmd_id])
    if cmd_id in SIMPLE_COMMANDS:
        return await _send(dev, *SIMPLE_COMMANDS[cmd_id])
    if cmd_id == MC.VOLUME and "volume" in params:
        return await _send(dev, "volume", int(params["volume"]))
    if cmd_id == MC.SELECT_SOURCE:
        wanted = params.get("source")
        for source_id, name in source_names(dev).items():
            if wanted in (name, source_id, dev.source_names().get(source_id)):
                return await _send(dev, "source", source_id)
        return ucapi.StatusCodes.BAD_REQUEST
    if cmd_id == MC.SELECT_SOUND_MODE:
        return await _select_preset(dev, params.get("mode"))
    return ucapi.StatusCodes.NOT_IMPLEMENTED


async def _select_preset(dev: OctavioDevice, name: Any) -> ucapi.StatusCodes:
    for preset in PRESET_IDS:
        if dev.preset_name(preset) == name:
            return await _send(dev, "preset", preset)
    if name == _tr(MODIFIED_LABELS):  # already the current state, nothing to load
        return ucapi.StatusCodes.OK
    return ucapi.StatusCodes.BAD_REQUEST


async def switch_command(
    entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None, websocket: Any = None
) -> ucapi.StatusCodes:
    dev = _device_of(entity)
    if dev is None:
        return ucapi.StatusCodes.NOT_FOUND
    value = {switch.Commands.ON: "on", switch.Commands.OFF: "off", switch.Commands.TOGGLE: "toggle"}
    if cmd_id not in value:
        return ucapi.StatusCodes.NOT_IMPLEMENTED
    return await _send(dev, entity.id.split(".", 1)[1], value[cmd_id])


async def select_command(
    entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None, websocket: Any = None
) -> ucapi.StatusCodes:
    dev = _device_of(entity)
    if dev is None:
        return ucapi.StatusCodes.NOT_FOUND
    params = params or {}
    if cmd_id == select.Commands.SELECT_OPTION:
        return await _select_preset(dev, params.get("option"))
    current = dev.state.get("preset")
    index = PRESET_IDS.index(current) if current in PRESET_IDS else -1
    target = {
        select.Commands.SELECT_FIRST: 0,
        select.Commands.SELECT_LAST: len(PRESET_IDS) - 1,
        select.Commands.SELECT_NEXT: (index + 1) % len(PRESET_IDS),
        select.Commands.SELECT_PREVIOUS: (index - 1) % len(PRESET_IDS),
    }.get(cmd_id)
    if target is None:
        return ucapi.StatusCodes.NOT_IMPLEMENTED
    return await _send(dev, "preset", PRESET_IDS[target])


def _step_option(options: list[str], current: Any, cmd_id: str) -> str | None:
    index = options.index(current) if current in options else -1
    target = {
        select.Commands.SELECT_FIRST: 0,
        select.Commands.SELECT_LAST: len(options) - 1,
        select.Commands.SELECT_NEXT: (index + 1) % len(options),
        select.Commands.SELECT_PREVIOUS: (index - 1) % len(options),
    }.get(cmd_id)
    return None if target is None else options[target]


async def setting_select_command(
    entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None, websocket: Any = None
) -> ucapi.StatusCodes:
    dev = _device_of(entity)
    if dev is None:
        return ucapi.StatusCodes.NOT_FOUND
    key = entity.id.split(".", 1)[1]
    options = setting_options(dev, key)
    if cmd_id == select.Commands.SELECT_OPTION:
        option = (params or {}).get("option")
    else:
        current = setting_select_attributes(dev, key)[select.Attributes.CURRENT_OPTION]
        option = _step_option(list(options), current, cmd_id)
        if option is None:
            return ucapi.StatusCodes.NOT_IMPLEMENTED
    if option not in options:
        return ucapi.StatusCodes.BAD_REQUEST
    return await _send(dev, key, options[option])


async def number_command(
    entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None, websocket: Any = None
) -> ucapi.StatusCodes:
    dev = _device_of(entity)
    if dev is None:
        return ucapi.StatusCodes.NOT_FOUND
    key = entity.id.split(".", 1)[1]
    params = params or {}
    current = dev.state.get(key)
    try:
        if cmd_id == number.Commands.SET_VALUE:
            value = float(params["value"])
        elif cmd_id in (number.Commands.INCREMENT, number.Commands.DECREMENT):
            if not isinstance(current, int):  # power_on_volume "last" or "limit"
                return ucapi.StatusCodes.BAD_REQUEST
            step = float(params.get("step") or 1)
            value = current + step if cmd_id == number.Commands.INCREMENT else current - step
        else:
            return ucapi.StatusCodes.NOT_IMPLEMENTED
    except (KeyError, TypeError, ValueError):
        return ucapi.StatusCodes.BAD_REQUEST
    return await _send(dev, key, min(100, max(0, round(value))))


async def keep_volume_command(
    entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None, websocket: Any = None
) -> ucapi.StatusCodes:
    """On: wake up at the volume used before standby; off: at the current volume."""
    dev = _device_of(entity)
    if dev is None:
        return ucapi.StatusCodes.NOT_FOUND
    if cmd_id == switch.Commands.TOGGLE:
        on = dev.state.get("power_on_volume") != "last"
    elif cmd_id in (switch.Commands.ON, switch.Commands.OFF):
        on = cmd_id == switch.Commands.ON
    else:
        return ucapi.StatusCodes.NOT_IMPLEMENTED
    if on:
        return await _send(dev, "power_on_volume", "last")
    volume = dev.state.get("volume")
    return await _send(
        dev, "power_on_volume", volume if isinstance(volume, int) else DEFAULT_POWER_ON_VOLUME
    )


async def button_command(
    entity: ucapi.Entity, cmd_id: str, params: dict[str, Any] | None, websocket: Any = None
) -> ucapi.StatusCodes:
    dev = _device_of(entity)
    if dev is None:
        return ucapi.StatusCodes.NOT_FOUND
    return await _send(dev, "preset", entity.id.rsplit("_", 1)[1])


# --- Devices -----------------------------------------------------------------


def add_device(cfg: DeviceConfig, info: dict[str, Any] | None = None) -> OctavioDevice:
    old = devices.pop(cfg.identifier, None)
    if old:
        loop.create_task(old.stop())
    dev = OctavioDevice(cfg, on_device_change, on_device_info)
    if info:
        dev.info = info  # preset names for the button labels
        cfg.keys = [k.get("key") for k in info.get("keys", [])]
        if dev.has_key("preset"):
            cfg.preset_names = {p: dev.preset_name(p) for p in PRESET_IDS}
    devices[cfg.identifier] = dev
    for entity in build_entities(dev):
        api.available_entities.remove(entity.id)
        api.available_entities.add(entity)
    dev.start()
    return dev


async def setup_device(host: str, token: str) -> ucapi.SetupAction:
    try:
        info = await fetch_info(host, DEFAULT_PORT, token)
    except OctavioError as err:
        _LOG.warning("Setup %s: %s", host, err)
        if "unauthorized" in str(err):
            return ucapi.SetupError(ucapi.IntegrationSetupError.AUTHORIZATION_ERROR)
        return ucapi.SetupError(ucapi.IntegrationSetupError.CONNECTION_REFUSED)
    model = info.get("model", "")
    if model not in MODELS:
        return ucapi.SetupError(ucapi.IntegrationSetupError.NOT_FOUND)
    identifier = device_id(info) or host.replace(".", "_")
    cfg = DeviceConfig(
        identifier=identifier,
        name=info.get("name") or f"Octavio {MODELS[model]}",
        host=host,
        port=DEFAULT_PORT,
        token=token,
        model=model,
    )
    add_device(cfg, info)
    save_configs()
    return ucapi.SetupComplete()


# --- Setup flow --------------------------------------------------------------

TEXT_TOKEN = {"en": "Password (only if the installer enabled one)", "fr": "Mot de passe (seulement si l'installateur en a activé un)"}


async def setup_handler(msg: ucapi.SetupDriver) -> ucapi.SetupAction:
    if isinstance(msg, ucapi.DriverSetupRequest):
        address = (msg.setup_data.get("address") or "").strip()
        token = (msg.setup_data.get("token") or "").strip()
        if address:
            return await setup_device(address, token)
        found = await discover()
        if not found:
            return ucapi.SetupError(ucapi.IntegrationSetupError.NOT_FOUND)
        items = [
            {"id": host, "label": {"en": f"{name} · {MODELS[model]} · {host}"}}
            for name, host, model in found
        ]
        return ucapi.RequestUserInput(
            {"en": "Select your Octavio product", "fr": "Choisissez votre produit Octavio"},
            [
                {
                    "id": "choice",
                    "label": {"en": "Product", "fr": "Produit"},
                    "field": {"dropdown": {"value": items[0]["id"], "items": items}},
                },
                {"id": "token", "label": TEXT_TOKEN, "field": {"text": {"value": token}}},
            ],
        )
    if isinstance(msg, ucapi.UserDataResponse):
        host = msg.input_values.get("choice", "")
        return await setup_device(host, (msg.input_values.get("token") or "").strip())
    if isinstance(msg, ucapi.AbortDriverSetup):
        _LOG.info("Setup aborted: %s", msg.error)
    return ucapi.SetupError()


# --- Remote events -----------------------------------------------------------


@api.listens_to(ucapi.Events.CONNECT)
async def on_connect(websocket: Any = None) -> None:
    await api.set_device_state(ucapi.DeviceStates.CONNECTED)
    if websocket is not None:
        await read_language(websocket)


async def read_language(websocket: Any) -> None:
    """Language set on the Remote, for the source list and sound modes."""
    global language
    try:
        cfg = await api.get_localization_cfg(websocket)
    except (TimeoutError, ConnectionError) as err:  # older Remote firmware
        _LOG.debug("Localization not available: %s", err)
        return
    code = (cfg or {}).get("language_code")
    if not isinstance(code, str) or not code:
        return
    code = code.replace("-", "_").split("_")[0].lower()
    if code != language:
        _LOG.info("Remote language: %s", code)
        language = code
        for dev in devices.values():
            on_device_change(dev)


@api.listens_to(ucapi.Events.SUBSCRIBE_ENTITIES)
async def on_subscribe(entity_ids: list[str]) -> None:
    for entity_id in entity_ids:
        dev = devices.get(entity_id.split(".", 1)[0])
        if dev is None:
            continue
        attrs = entity_attributes(dev, entity_id)
        if attrs is not None:
            api.configured_entities.update_attributes(entity_id, attrs)


async def main() -> None:
    logging.basicConfig(
        level=os.getenv("UC_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    driver_json = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "driver.json")
    if not os.path.exists(driver_json):  # packaged layout: driver.json beside bin/
        driver_json = "driver.json"
    await api.init(driver_json, setup_handler)
    for cfg in load_configs():
        add_device(cfg)


if __name__ == "__main__":
    loop.run_until_complete(main())
    loop.run_forever()
