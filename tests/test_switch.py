"""Test the BLE Battery Management System integration switch platform."""

import asyncio
from datetime import timedelta
import json
from pathlib import Path
from typing import Final

from aiobmsble import BMSTimeoutError
from aiobmsble.basebms import BaseBMS
from habluetooth import BluetoothServiceInfoBleak
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.bms_ble.const import BALANCER_POLL_INTERVAL, DOMAIN
from custom_components.bms_ble.jk_control import JkUnsupportedError, JkWriteVerifyError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import homeassistant.util.dt as dt_util

from .bluetooth import inject_bluetooth_service_info_bleak
from .conftest import mock_config, mock_devinfo_min, mock_update_min

JK_ID: Final[str] = "switch.config_test_jikong_bms_balancer"
UNIQUE_ID: Final[str] = f"{DOMAIN}-cc:cc:cc:cc:cc:cc-balancer_switch"
COMP_DIR: Final[Path] = Path(__file__).parent.parent / "custom_components" / "bms_ble"


def _state(hass: HomeAssistant) -> str:
    """Return the balancer switch state string (fails if entity is missing)."""
    state = hass.states.get(JK_ID)
    assert state is not None
    return state.state


class FakeJkControl:
    """Recording replacement for async_jk_get_balancer/async_jk_set_balancer."""

    def __init__(  # noqa: D107
        self, monkeypatch: pytest.MonkeyPatch, state: bool = False
    ) -> None:
        self.state = state
        self.get_exc: Exception | None = None
        self.set_exc: Exception | None = None
        self.gate: asyncio.Event | None = None  # blocks reads until set
        self.gets: list[BaseBMS] = []
        self.sets: list[tuple[BaseBMS, bool]] = []
        monkeypatch.setattr(
            "custom_components.bms_ble.switch.async_jk_get_balancer", self.get
        )
        monkeypatch.setattr(
            "custom_components.bms_ble.switch.async_jk_set_balancer", self.set
        )

    async def get(self, bms: BaseBMS) -> bool:
        """Fake read."""
        self.gets.append(bms)
        if self.gate is not None:
            await self.gate.wait()
        if self.get_exc:
            raise self.get_exc
        return self.state

    async def set(self, bms: BaseBMS, on: bool) -> bool:
        """Fake write."""
        self.sets.append((bms, on))
        if self.set_exc:
            raise self.set_exc
        self.state = on
        return on


async def _setup(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    bt_discovery: BluetoothServiceInfoBleak,
    bms: str = "jikong_bms",
) -> MockConfigEntry:
    monkeypatch.setattr(f"aiobmsble.bms.{bms}.BMS.device_info", mock_devinfo_min)
    monkeypatch.setattr(f"aiobmsble.bms.{bms}.BMS.update", mock_update_min)
    config: MockConfigEntry = mock_config(bms)
    config.add_to_hass(hass)
    inject_bluetooth_service_info_bleak(hass, bt_discovery)
    assert await hass.config_entries.async_setup(config.entry_id)
    await hass.async_block_till_done()
    assert config.state is ConfigEntryState.LOADED
    return config


async def _advance(hass: HomeAssistant, seconds: int) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


def test_poll_interval_and_translation() -> None:
    """Poll interval and translation key are defined."""
    assert BALANCER_POLL_INTERVAL == 600
    for name in ("strings.json", "translations/en.json"):
        strings = json.loads((COMP_DIR / name).read_text(encoding="utf-8"))
        assert strings["entity"]["switch"]["balancer_switch"]["name"] == "Balancer"


@pytest.mark.usefixtures(
    "enable_bluetooth", "patch_default_bleak_client", "patch_entity_enabled_default"
)
async def test_no_switch_for_other_bms(
    monkeypatch: pytest.MonkeyPatch,
    bt_discovery: BluetoothServiceInfoBleak,
    hass: HomeAssistant,
) -> None:
    """Non-JK BMS types get no switch entities."""
    fake = FakeJkControl(monkeypatch)
    await _setup(hass, monkeypatch, bt_discovery, "dummy_bms")

    assert hass.states.async_all(["switch"]) == []
    assert fake.gets == []


@pytest.mark.usefixtures("enable_bluetooth", "patch_default_bleak_client")
async def test_disabled_by_default(
    monkeypatch: pytest.MonkeyPatch,
    bt_discovery: BluetoothServiceInfoBleak,
    hass: HomeAssistant,
) -> None:
    """The switch is registered as config entity, but disabled by default."""
    FakeJkControl(monkeypatch)
    await _setup(hass, monkeypatch, bt_discovery)

    assert hass.states.get(JK_ID) is None
    entry = er.async_get(hass).async_get_entity_id("switch", DOMAIN, UNIQUE_ID)
    assert entry is not None
    reg = er.async_get(hass).async_get(entry)
    assert reg is not None
    assert reg.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert reg.entity_category == "config"


@pytest.mark.usefixtures(
    "enable_bluetooth", "patch_default_bleak_client", "patch_entity_enabled_default"
)
async def test_initial_state_and_no_write(
    monkeypatch: pytest.MonkeyPatch,
    bt_discovery: BluetoothServiceInfoBleak,
    hass: HomeAssistant,
) -> None:
    """State comes from one read at startup; nothing is ever written."""
    fake = FakeJkControl(monkeypatch, state=True)
    config = await _setup(hass, monkeypatch, bt_discovery)

    state = hass.states.get(JK_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert len(fake.gets) == 1
    assert fake.gets[0] is config.runtime_data.bms
    entry = er.async_get(hass).async_get(JK_ID)
    assert entry is not None
    assert entry.unique_id == UNIQUE_ID

    await _advance(hass, BALANCER_POLL_INTERVAL // 2)
    assert fake.sets == []


@pytest.mark.usefixtures(
    "enable_bluetooth", "patch_default_bleak_client", "patch_entity_enabled_default"
)
@pytest.mark.parametrize("exc", [HomeAssistantError("boom"), TimeoutError("boom")])
async def test_read_failure_gives_unknown(
    monkeypatch: pytest.MonkeyPatch,
    bt_discovery: BluetoothServiceInfoBleak,
    hass: HomeAssistant,
    exc: Exception,
) -> None:
    """A failing startup read keeps the entity with unknown state."""
    fake = FakeJkControl(monkeypatch)
    fake.get_exc = exc
    await _setup(hass, monkeypatch, bt_discovery)

    state = hass.states.get(JK_ID)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert fake.sets == []


@pytest.mark.usefixtures(
    "enable_bluetooth", "patch_default_bleak_client", "patch_entity_enabled_default"
)
async def test_turn_on_off(
    monkeypatch: pytest.MonkeyPatch,
    bt_discovery: BluetoothServiceInfoBleak,
    hass: HomeAssistant,
) -> None:
    """Services call the setter with the right value and update the state."""
    fake = FakeJkControl(monkeypatch, state=False)
    config = await _setup(hass, monkeypatch, bt_discovery)
    bms = config.runtime_data.bms
    assert _state(hass) == STATE_OFF

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": JK_ID}, blocking=True
    )
    assert fake.sets == [(bms, True)]
    assert _state(hass) == STATE_ON

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": JK_ID}, blocking=True
    )
    assert fake.sets == [(bms, True), (bms, False)]
    assert _state(hass) == STATE_OFF


@pytest.mark.usefixtures(
    "enable_bluetooth", "patch_default_bleak_client", "patch_entity_enabled_default"
)
async def test_set_failure_propagates(
    monkeypatch: pytest.MonkeyPatch,
    bt_discovery: BluetoothServiceInfoBleak,
    hass: HomeAssistant,
) -> None:
    """A failing write raises to the caller and leaves the state unchanged."""
    fake = FakeJkControl(monkeypatch, state=False)
    await _setup(hass, monkeypatch, bt_discovery)
    fake.set_exc = HomeAssistantError("write failed")

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": JK_ID}, blocking=True
        )

    assert len(fake.sets) == 1  # no retry
    assert _state(hass) == STATE_OFF


@pytest.mark.usefixtures(
    "enable_bluetooth", "patch_default_bleak_client", "patch_entity_enabled_default"
)
async def test_periodic_read_and_unload(
    monkeypatch: pytest.MonkeyPatch,
    bt_discovery: BluetoothServiceInfoBleak,
    hass: HomeAssistant,
) -> None:
    """State is re-read every poll interval; the timer ends with unload."""
    fake = FakeJkControl(monkeypatch, state=False)
    config = await _setup(hass, monkeypatch, bt_discovery)
    assert _state(hass) == STATE_OFF
    assert len(fake.gets) == 1

    fake.state = True  # changed on the device, e.g. via the JK app
    await _advance(hass, BALANCER_POLL_INTERVAL + 1)
    assert len(fake.gets) == 2
    assert _state(hass) == STATE_ON
    assert fake.sets == []

    assert await hass.config_entries.async_unload(config.entry_id)
    await hass.async_block_till_done()
    reads = len(fake.gets)

    await _advance(hass, 3 * BALANCER_POLL_INTERVAL)
    assert len(fake.gets) == reads


@pytest.mark.usefixtures(
    "enable_bluetooth", "patch_default_bleak_client", "patch_entity_enabled_default"
)
async def test_initial_read_is_background_task(
    monkeypatch: pytest.MonkeyPatch,
    bt_discovery: BluetoothServiceInfoBleak,
    hass: HomeAssistant,
) -> None:
    """A slow initial read does not block setup; the value appears afterwards."""
    fake = FakeJkControl(monkeypatch, state=True)
    fake.gate = asyncio.Event()
    try:
        config = await asyncio.wait_for(_setup(hass, monkeypatch, bt_discovery), 5)
        assert config.state is ConfigEntryState.LOADED
        assert _state(hass) == STATE_UNKNOWN
    finally:
        fake.gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(fake.gets) == 1
    assert _state(hass) == STATE_ON


@pytest.mark.usefixtures(
    "enable_bluetooth", "patch_default_bleak_client", "patch_entity_enabled_default"
)
@pytest.mark.parametrize(
    ("exc", "key"),
    [
        (BMSTimeoutError("boom"), "balancer_write_failed"),
        (TimeoutError("boom"), "balancer_write_failed"),
        (JkUnsupportedError(), "balancer_unsupported"),
        (JkWriteVerifyError(), "balancer_verify_failed"),
    ],
)
@pytest.mark.parametrize("service", ["turn_on", "turn_off"])
async def test_service_errors_are_translated(
    monkeypatch: pytest.MonkeyPatch,
    bt_discovery: BluetoothServiceInfoBleak,
    hass: HomeAssistant,
    exc: Exception,
    key: str,
    service: str,
) -> None:
    """Write errors become translated HomeAssistantErrors; state is unchanged."""
    fake = FakeJkControl(monkeypatch, state=service == "turn_off")
    await _setup(hass, monkeypatch, bt_discovery)
    before = _state(hass)
    fake.set_exc = exc

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "switch", service, {"entity_id": JK_ID}, blocking=True
        )

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == key
    assert len(fake.sets) == 1
    assert _state(hass) == before


@pytest.mark.parametrize(
    "name", ["strings.json", "translations/en.json", "translations/de.json"]
)
def test_exception_translations_exist(name: str) -> None:
    """All balancer exception keys have a message in every translation file."""
    exceptions = json.loads((COMP_DIR / name).read_text(encoding="utf-8"))["exceptions"]
    for key in (
        "balancer_write_failed",
        "balancer_unsupported",
        "balancer_verify_failed",
    ):
        assert exceptions[key]["message"].strip()


@pytest.mark.usefixtures(
    "enable_bluetooth", "patch_default_bleak_client", "patch_entity_enabled_default"
)
async def test_unsupported_read_stops_polling(
    monkeypatch: pytest.MonkeyPatch,
    bt_discovery: BluetoothServiceInfoBleak,
    hass: HomeAssistant,
) -> None:
    """After JkUnsupportedError no further reads are scheduled."""
    fake = FakeJkControl(monkeypatch)
    fake.get_exc = JkUnsupportedError()
    await _setup(hass, monkeypatch, bt_discovery)
    assert len(fake.gets) == 1

    await _advance(hass, BALANCER_POLL_INTERVAL + 1)
    await _advance(hass, 2 * BALANCER_POLL_INTERVAL + 2)

    assert len(fake.gets) == 1
    assert _state(hass) == STATE_UNKNOWN


@pytest.mark.usefixtures(
    "enable_bluetooth", "patch_default_bleak_client", "patch_entity_enabled_default"
)
async def test_other_read_errors_keep_polling(
    monkeypatch: pytest.MonkeyPatch,
    bt_discovery: BluetoothServiceInfoBleak,
    hass: HomeAssistant,
) -> None:
    """Transient read errors do not stop the poll timer."""
    fake = FakeJkControl(monkeypatch, state=True)
    fake.get_exc = BMSTimeoutError("boom")
    await _setup(hass, monkeypatch, bt_discovery)
    assert _state(hass) == STATE_UNKNOWN

    fake.get_exc = None
    await _advance(hass, BALANCER_POLL_INTERVAL + 1)

    assert len(fake.gets) == 2
    assert _state(hass) == STATE_ON
