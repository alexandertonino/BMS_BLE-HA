"""Support for BMS BLE switch."""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, override

from aiobmsble import BMSError

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import BTBmsConfigEntry
from .const import BALANCER_POLL_INTERVAL, DOMAIN, LOGGER
from .coordinator import BTBmsCoordinator
from .jk_control import (
    JkUnsupportedError,
    async_jk_get_balancer,
    async_jk_set_balancer,
    is_jk_bms,
)

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BTBmsConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add switch for passed config_entry in Home Assistant."""
    bms: BTBmsCoordinator = config_entry.runtime_data
    if is_jk_bms(bms.bms):
        async_add_entities(
            [BmsBalancerSwitch(bms, format_mac(config_entry.unique_id), config_entry)]
        )


# pylint: disable=abstract-method
class BmsBalancerSwitch(CoordinatorEntity[BTBmsCoordinator], SwitchEntity):
    """Balancer switch for BMS BLE."""

    _attr_has_entity_name = True
    entity_description = SwitchEntityDescription(
        key="balancer_switch",
        translation_key="balancer_switch",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
    )

    def __init__(
        self,
        bms: BTBmsCoordinator,
        unique_id: str,
        config_entry: BTBmsConfigEntry,
    ) -> None:
        """Initialize balancer switch."""
        self._attr_unique_id = f"{DOMAIN}-{unique_id}-balancer_switch"
        self._attr_device_info = bms.device_info
        self._attr_is_on = None
        self._entry: BTBmsConfigEntry = config_entry
        self._unsub_poll: Callable[[], None] | None = None
        super().__init__(bms)

    def _cancel_poll(self) -> None:
        """Cancel the poll timer if set."""
        if self._unsub_poll:
            self._unsub_poll()
            self._unsub_poll = None

    @override
    async def async_added_to_hass(self) -> None:
        """Run when entity about to be added to hass."""
        await super().async_added_to_hass()
        self._unsub_poll = async_track_time_interval(
            self.hass, self._async_poll, timedelta(seconds=BALANCER_POLL_INTERVAL)
        )
        self.async_on_remove(self._cancel_poll)
        self._entry.async_create_background_task(
            self.hass, self._async_read(), "bms_ble balancer initial read"
        )

    async def _async_read(self) -> None:
        """Read balancer state from BMS."""
        try:
            is_on = await async_jk_get_balancer(self.coordinator.bms)
        except JkUnsupportedError:
            LOGGER.warning("balancer switch not supported by this BMS firmware")
            self._cancel_poll()
            return
        except HomeAssistantError, TimeoutError, BMSError:
            LOGGER.debug("Failed to read balancer state", exc_info=True)
            return
        self._attr_is_on = is_on
        self.async_write_ha_state()

    async def _async_poll(self, _now: datetime) -> None:
        """Poll callback."""
        await self._async_read()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on balancer."""
        await self._async_set(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off balancer."""
        await self._async_set(False)

    async def _async_set(self, on: bool) -> None:
        """Write balancer state and translate library errors."""
        try:
            self._attr_is_on = await async_jk_set_balancer(self.coordinator.bms, on)
        except (BMSError, TimeoutError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="balancer_write_failed"
            ) from err
        self.async_write_ha_state()
