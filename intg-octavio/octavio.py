"""Octavio Bridge / StreamG2 device: IP control API client with live state.

Protocol: PROTOCOL.md of the device service (API v1). The device pushes its
state over the WebSocket /v1/events; commands are PUT /v1/<key>.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import aiohttp

_LOG = logging.getLogger(__name__)

DEFAULT_PORT = 8091
SERVICE_TYPE = "_octavio-ctrl._tcp.local."
MODELS = {"bridge": "Bridge", "streamg2": "StreamG2"}
TIMEOUT = aiohttp.ClientTimeout(total=30)
RETRY_MAX = 60
INFO_REFRESH = 60  # seconds; names can change in the app without any event


class OctavioError(Exception):
    """Command refused or device unreachable."""


@dataclass
class DeviceConfig:
    """One configured device, persisted by the driver."""

    identifier: str
    name: str
    host: str
    port: int = DEFAULT_PORT
    token: str = ""
    model: str = "bridge"
    # Last preset names read, so the buttons keep them across driver restarts.
    preset_names: dict[str, str] = field(default_factory=dict)
    # Last keys read and THX seen available: entities offered before the device answers.
    keys: list[str] = field(default_factory=list)
    thx_seen: bool = False


class OctavioDevice:
    """Keeps the state of one device and sends its commands."""

    def __init__(
        self,
        config: DeviceConfig,
        on_change: Callable[[OctavioDevice], None],
        on_info: Callable[[OctavioDevice], None] | None = None,
    ) -> None:
        self.config = config
        self.state: dict[str, Any] = {}
        self.info: dict[str, Any] = {}
        self.connected = False
        self._on_change = on_change
        self._on_info = on_info
        self._session: aiohttp.ClientSession | None = None
        self._task: asyncio.Task | None = None
        self._info_task: asyncio.Task | None = None

    @property
    def _base(self) -> str:
        return f"http://{self.config.host}:{self.config.port}/v1"

    @property
    def _headers(self) -> dict[str, str]:
        headers = {"X-Octavio-Client": "unfolded-circle"}
        if self.config.token:
            headers["Authorization"] = f"Bearer {self.config.token}"
        return headers

    def has_key(self, key: str) -> bool:
        if "keys" not in self.info:  # not read yet
            return key in self.config.keys
        return any(k.get("key") == key for k in self.info.get("keys", []))

    def preset_name(self, preset_id: str) -> str:
        if "presets" not in self.info:  # not read yet
            return self.config.preset_names.get(preset_id) or f"Preset {preset_id}"
        for preset in self.info["presets"]:
            if preset.get("id") == preset_id:
                return preset.get("name") or f"Preset {preset_id}"
        return f"Preset {preset_id}"

    def source_names(self) -> dict[str, str]:
        return {s["id"]: s["name"] for s in self.info.get("sources", [])}

    # Lifecycle.

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())
        if self._info_task is None or self._info_task.done():
            self._info_task = asyncio.create_task(self._refresh_info())

    async def stop(self) -> None:
        for task in (self._task, self._info_task):
            if task:
                task.cancel()
        self._task = self._info_task = None
        if self._session:
            await self._session.close()
            self._session = None
        self.connected = False

    def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=TIMEOUT)
        return self._session

    async def _run(self) -> None:
        delay = 2
        while True:
            try:
                self._set_info(await self.request("GET", "/info"))
                session = self._ensure_session()
                async with session.ws_connect(
                    self._base + "/events", headers=self._headers, heartbeat=30
                ) as ws:
                    delay = 2
                    async for msg in ws:
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            break
                        self._ingest(json.loads(msg.data))
            except asyncio.CancelledError:
                raise
            except (aiohttp.ClientError, OctavioError, TimeoutError, ValueError) as err:
                _LOG.debug("%s: %s", self.config.name, err)
            if self.connected:
                _LOG.info("%s: connection lost", self.config.name)
                self.connected = False
                self._on_change(self)
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_MAX)

    async def _refresh_info(self) -> None:
        while True:
            await asyncio.sleep(INFO_REFRESH)
            if not self.connected:
                continue
            try:
                info = await self.request("GET", "/info")
            except OctavioError as err:
                _LOG.debug("%s: info: %s", self.config.name, err)
                continue
            if info != self.info:
                self._set_info(info)
                self._on_change(self)

    def _set_info(self, info: dict[str, Any]) -> None:
        changed = info != self.info
        self.info = info
        if changed and self._on_info:
            self._on_info(self)

    def _ingest(self, msg: dict[str, Any]) -> None:
        if "state" in msg:
            self.state = dict(msg["state"])
            if not self.connected:
                _LOG.info("%s: connected", self.config.name)
            self.connected = True
        elif "key" in msg:
            self.state[msg["key"]] = msg["value"]
        self._on_change(self)

    # HTTP.

    async def request(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        session = self._ensure_session()
        try:
            async with session.request(
                method, self._base + path, json=body, headers=self._headers
            ) as resp:
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise OctavioError(str(err)) from err
        if not isinstance(data, dict):
            raise OctavioError("unexpected answer")
        if data.get("ok") is False:
            error = data.get("error") or {}
            raise OctavioError(f"{error.get('code')}: {error.get('message')}")
        return data

    async def command(self, key: str, value: str | int) -> None:
        """Send a command; the event stream confirms the change."""
        await self.request("PUT", f"/{key}", {"value": str(value)})


async def fetch_info(host: str, port: int = DEFAULT_PORT, token: str = "") -> dict[str, Any]:
    """Read /v1/info once (setup)."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        try:
            async with session.get(f"http://{host}:{port}/v1/info", headers=headers) as resp:
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise OctavioError(str(err)) from err
    if not isinstance(data, dict) or data.get("ok") is False or "model" not in data:
        raise OctavioError(str((data or {}).get("error", "not an Octavio device")))
    return data


def device_id(info: dict[str, Any]) -> str:
    """Same identifier as the mDNS TXT "id": serial number, else MAC address."""
    return info.get("serial") or (info.get("mac") or "").replace(":", "").lower()


async def discover(timeout: float = 4.0) -> list[tuple[str, str, str]]:
    """Return (name, host, model) for each Octavio device announced on the LAN."""
    from zeroconf import ServiceStateChange
    from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

    names: list[str] = []

    def on_change(zeroconf: Any, service_type: str, name: str, state_change: Any) -> None:
        if state_change == ServiceStateChange.Added and name not in names:
            names.append(name)

    found: list[tuple[str, str, str]] = []
    try:
        aiozc = AsyncZeroconf()
    except OSError as err:
        _LOG.warning("mDNS unavailable: %s", err)
        return found
    browser = AsyncServiceBrowser(aiozc.zeroconf, [SERVICE_TYPE], handlers=[on_change])
    await asyncio.sleep(timeout)
    for name in names:
        info = AsyncServiceInfo(SERVICE_TYPE, name)
        if not await info.async_request(aiozc.zeroconf, 3000):
            continue
        addresses = info.parsed_addresses()
        model = (info.properties.get(b"model") or b"").decode()
        if addresses and model in MODELS:
            found.append((name.split("._")[0], addresses[0], model))
    await browser.async_cancel()
    await aiozc.async_close()
    return found
