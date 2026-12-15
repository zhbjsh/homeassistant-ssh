"""Platform for update integration."""

from __future__ import annotations

from collections.abc import Iterator
import re
from typing import Any

import aiohttp
from awesomeversion import AwesomeVersion
from ssh_terminal_manager import VersionSensor

from homeassistant.components.update import (
    ENTITY_ID_FORMAT,
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_platform
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import generate_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .base_entity import BaseSensorEntity
from .coordinator import SensorCommandCoordinator
from .entry_data import EntryData
from .helpers import get_child_add_handler, get_child_remove_handler

RELEASE_URL_SUFFIX = "_release_url"
PICTURE_SUFFIX = "_entity_picture"
ENTITY_NAME = "Update"
GITHUB_RELEASES_URL = re.compile(r"^https://github\.com/([^/]+)/([^/]+)/releases")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the update platform."""
    entry_data: EntryData = hass.data[entry.domain][entry.entry_id]
    entities = await async_get_entities(hass, entry_data)
    async_add_entities(entities)


async def async_get_entities(
    hass: HomeAssistant,
    entry_data: EntryData,
) -> list[UpdateEntity]:
    """Get update entities."""
    platform = entity_platform.async_get_current_platform()
    handle_child_add = get_child_add_handler(hass, platform, entry_data, Entity)
    handle_child_remove = get_child_remove_handler(hass, platform, entry_data, Entity)
    ignored_keys = entry_data.ignored_sensor_keys
    entities = []

    for sensor in entry_data.manager.sensors_by_key.values():
        if not (isinstance(sensor, VersionSensor) and sensor.latest):
            continue
        if ignored_keys and sensor.key in ignored_keys:
            continue
        if sensor.dynamic:
            sensor.on_child_add.subscribe(handle_child_add)
            sensor.on_child_remove.subscribe(handle_child_remove)
            continue
        entities.append(Entity(entry_data, sensor))

    return entities


def _iter_sensor_command_coordinators(entry_data: Any) -> Iterator[SensorCommandCoordinator]:
    """Find all sensor command coordinators of a device."""
    if not hasattr(entry_data, "__dict__"):
        return
    for value in vars(entry_data).values():
        if isinstance(value, SensorCommandCoordinator):
            yield value
            continue
        if isinstance(value, dict):
            items = value.values()
        elif isinstance(value, (list, tuple, set)):
            items = value
        else:
            continue
        for item in items:
            if isinstance(item, SensorCommandCoordinator):
                yield item


class Entity(BaseSensorEntity, UpdateEntity):
    _entity_id_format = ENTITY_ID_FORMAT
    _sensor: VersionSensor

    def __init__(self, entry_data: EntryData, sensor: VersionSensor) -> None:
        super().__init__(entry_data, sensor)
        self._latest_sensor = self._manager.sensors_by_key.get(sensor.latest)
        # Entity ID from the app key only (update.zigbee2mqtt), no server name
        self.entity_id = generate_entity_id(
            ENTITY_ID_FORMAT, self.key, hass=self.coordinator.hass
        )

    @property
    def name(self) -> str | None:
        """Entity name, shown together with the app device name (Zigbee2MQTT Update)."""
        return ENTITY_NAME

    @property
    def device_info(self) -> DeviceInfo:
        """Give every app its own device, connected via the server device."""
        domain = self._config_entry.domain
        server_id = self._config_entry.unique_id
        return DeviceInfo(
            identifiers={(domain, f"{server_id}_{self.key}")},
            name=self._sensor.name or self.key,
            via_device=(domain, server_id),
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def supported_features(self) -> UpdateEntityFeature:
        features = UpdateEntityFeature(0)
        if self._sensor.controllable:
            features |= UpdateEntityFeature.INSTALL
        if self._github_repo:
            features |= UpdateEntityFeature.RELEASE_NOTES
        return features

    @property
    def title(self) -> str:
        return self._sensor.name or self.key

    @property
    def installed_version(self) -> str:
        return self._sensor.value

    @property
    def latest_version(self) -> str | None:
        return self._latest_sensor.value if self._latest_sensor else None

    @property
    def entity_picture(self) -> str | None:
        picture = self._manager.sensors_by_key.get(f"{self.key}{PICTURE_SUFFIX}")
        if picture and picture.value:
            return str(picture.value)
        return super().entity_picture

    @property
    def release_url(self) -> str | None:
        url_sensor = self._manager.sensors_by_key.get(f"{self.key}{RELEASE_URL_SUFFIX}")
        if url_sensor and url_sensor.value:
            return str(url_sensor.value)
        return None

    @property
    def _github_repo(self) -> str | None:
        url = self.release_url
        if not url:
            return None
        match = GITHUB_RELEASES_URL.match(url)
        if not match:
            return None
        return f"{match.group(1)}/{match.group(2)}"

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        try:
            return AwesomeVersion(latest_version) > AwesomeVersion(installed_version)
        except Exception:  # noqa: BLE001
            return latest_version != installed_version

    async def async_release_notes(self) -> str | None:
        repo = self._github_repo
        if not repo:
            return None
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                f"https://api.github.com/repos/{repo}/releases/latest",
                headers={"Accept": "application/vnd.github+json"},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as response:
                if response.status != 200:
                    return None
                data = await response.json()
        except Exception:  # noqa: BLE001
            return None
        return data.get("body") or None

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        value = version or self.latest_version
        try:
            await self.coordinator.async_set_sensor_value(self.key, value)
        finally:
            await self._async_refresh_versions()

    async def _async_refresh_versions(self) -> None:
        """Read installed and latest version again right after an update."""
        entry_data = self.coordinator._entry_data  # noqa: SLF001
        for coordinator in _iter_sensor_command_coordinators(entry_data):
            keys = {sensor.key for sensor in coordinator._command.sensors}  # noqa: SLF001
            if self.key in keys:
                await coordinator.async_refresh()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        if self._latest_sensor:
            self._latest_sensor.on_update.subscribe(self._handle_sensor_update)

    async def async_will_remove_from_hass(self) -> None:
        if self._latest_sensor:
            self._latest_sensor.on_update.unsubscribe(self._handle_sensor_update)

        await super().async_will_remove_from_hass()
