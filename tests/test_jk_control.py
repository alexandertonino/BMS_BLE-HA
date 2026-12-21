"""Test the JK BMS balancer control helpers."""

from typing import Final

from aiobmsble import BMSTimeoutError
from aiobmsble.bms.dummy_bms import BMS as DummyBMS
from aiobmsble.bms.jikong_bms import BMS as JkBMS
import pytest

from custom_components.bms_ble import jk_control
from custom_components.bms_ble.jk_control import (
    JK_CMD_CELL_INFO,
    JK_FRAME_SETTINGS,
    JK_MIN_SW,
    JK_POS_BALANCER,
    JK_REG_BALANCER,
    JkUnsupportedError,
    JkWriteVerifyError,
    async_jk_get_balancer,
    async_jk_set_balancer,
    is_jk_bms,
)
from homeassistant.exceptions import HomeAssistantError

from .bluetooth import generate_ble_device
from .conftest import mock_bms

WRITE_HANDLE: Final[int] = 0x2A

# independent reference: header AA 55 90 EB, cmd 0x1F, len 4, LE value, zero pad, checksum
FRAME_ON: Final[bytes] = bytes.fromhex("aa5590eb1f0401000000" + "00" * 9 + "9e")
FRAME_OFF: Final[bytes] = bytes.fromhex("aa5590eb1f0400000000" + "00" * 9 + "9d")
READ_FRAME: Final[bytes] = bytes.fromhex("aa5590eb9600" + "00" * 13 + "10")


def _settings_frame(balancer: int) -> bytes:
    """Return a synthetic 300 byte settings frame."""
    frame = bytearray(300)
    frame[:4] = b"\x55\xaa\xeb\x90"
    frame[4] = 0x01
    frame[126] = balancer
    return bytes(frame)


class FakeJk:
    """Patch connect/await_msg of a real JK BMS, recording all traffic."""

    def __init__(  # noqa: D107
        self,
        bms: JkBMS,
        monkeypatch: pytest.MonkeyPatch,
        *,
        sw_version: int = 15,
        balancer: int = 0,
        follow_writes: bool = True,
        write_exc: Exception | None = None,
        read_exc: Exception | None = None,
    ) -> None:
        self.bms = bms
        self.sw_version = sw_version
        self.balancer = balancer
        self.follow_writes = follow_writes
        self.write_exc = write_exc
        self.read_exc = read_exc
        self.calls: list[tuple[bytes, int | str | None, bool]] = []
        self.connects = 0
        monkeypatch.setattr(bms, "_connect", self._connect)
        monkeypatch.setattr(bms, "_await_msg", self._await_msg)

    async def _connect(self) -> None:
        self.connects += 1
        self.bms._sw_version = self.sw_version
        self.bms._char_write_handle = WRITE_HANDLE

    async def _await_msg(
        self,
        data: bytes,
        char: int | str | None = None,
        *,
        await_notify: bool = True,
        max_size: int = 0,
    ) -> None:
        assert self.bms._op_lock.locked(), "operation must hold the BMS lock"
        self.calls.append((data, char, await_notify))
        if data[4] == JK_REG_BALANCER:
            if self.write_exc:
                raise self.write_exc
            if self.follow_writes:
                self.balancer = data[6]
            return
        assert data == READ_FRAME
        assert self.bms._valid_reply == JK_FRAME_SETTINGS
        self.bms._msg = _settings_frame(self.balancer)
        self.bms._msg_event.set()
        if self.read_exc:
            raise self.read_exc

    @property
    def writes(self) -> list[bytes]:
        """Return all write frames sent."""
        return [c[0] for c in self.calls if c[0][4] == JK_REG_BALANCER]


@pytest.fixture
def jk_bms() -> JkBMS:
    """Return a real JK BMS instance with dummy device."""
    return JkBMS(
        generate_ble_device("cc:cc:cc:cc:cc:cc", "JK-B2A8S20P", details={"path": None})
    )


def _assert_restored(bms: JkBMS) -> None:
    assert bms._valid_reply == 0x02
    assert not bms._msg_event.is_set()
    assert not bms._op_lock.locked()


def test_constants() -> None:
    """Pin the protocol constants."""
    assert JK_REG_BALANCER == 0x1F
    assert JK_FRAME_SETTINGS == 0x01
    assert JK_POS_BALANCER == 126
    assert JK_MIN_SW == 11
    assert JK_CMD_CELL_INFO == 0x96
    assert issubclass(JkUnsupportedError, HomeAssistantError)
    assert issubclass(JkWriteVerifyError, HomeAssistantError)
    assert jk_control.JkUnsupportedError is JkUnsupportedError


def test_is_jk_bms(jk_bms: JkBMS) -> None:
    """Only JK BMS instances are detected."""
    assert is_jk_bms(jk_bms)
    assert not is_jk_bms(mock_bms())
    assert not is_jk_bms(
        DummyBMS(generate_ble_device("cc:cc:cc:cc:cc:cc", "x", details={"path": None}))
    )


@pytest.mark.parametrize("raw", [0, 1])
async def test_get_balancer(
    jk_bms: JkBMS, monkeypatch: pytest.MonkeyPatch, raw: int
) -> None:
    """Read balancer switch via cell info request with settings frame as reply."""
    fake = FakeJk(jk_bms, monkeypatch, balancer=raw)

    assert await async_jk_get_balancer(jk_bms) is bool(raw)

    assert fake.connects == 1
    assert fake.calls == [(READ_FRAME, WRITE_HANDLE, True)]
    assert fake.writes == []
    _assert_restored(jk_bms)


async def test_get_balancer_unsupported_sw(
    jk_bms: JkBMS, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Old firmware is rejected without sending anything."""
    fake = FakeJk(jk_bms, monkeypatch, sw_version=JK_MIN_SW - 1)

    with pytest.raises(JkUnsupportedError):
        await async_jk_get_balancer(jk_bms)

    assert fake.calls == []
    _assert_restored(jk_bms)


async def test_get_balancer_min_sw_ok(
    jk_bms: JkBMS, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Firmware exactly at the minimum is accepted."""
    FakeJk(jk_bms, monkeypatch, sw_version=JK_MIN_SW, balancer=1)
    assert await async_jk_get_balancer(jk_bms) is True


@pytest.mark.parametrize("exc", [BMSTimeoutError("timeout"), TimeoutError("timeout")])
async def test_get_balancer_timeout(
    jk_bms: JkBMS, monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    """A timeout propagates (as BMSTimeoutError) and state is restored."""
    FakeJk(jk_bms, monkeypatch, read_exc=exc)

    with pytest.raises(BMSTimeoutError):
        await async_jk_get_balancer(jk_bms)

    _assert_restored(jk_bms)


@pytest.mark.parametrize(
    ("on", "frame"), [(True, FRAME_ON), (False, FRAME_OFF)], ids=["on", "off"]
)
async def test_set_balancer(
    jk_bms: JkBMS, monkeypatch: pytest.MonkeyPatch, on: bool, frame: bytes
) -> None:
    """Write exactly one frame without waiting for a reply, then verify via read."""
    fake = FakeJk(jk_bms, monkeypatch, balancer=int(not on))

    assert await async_jk_set_balancer(jk_bms, on) is on

    assert len(frame) == 20
    assert JkBMS._cmd(0x1F, int(on).to_bytes(4, "little")) == frame
    assert fake.calls == [
        (frame, WRITE_HANDLE, False),
        (READ_FRAME, WRITE_HANDLE, True),
    ]
    _assert_restored(jk_bms)


async def test_set_balancer_unsupported_sw(
    jk_bms: JkBMS, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Old firmware: no frame at all is sent."""
    fake = FakeJk(jk_bms, monkeypatch, sw_version=JK_MIN_SW - 1)

    with pytest.raises(JkUnsupportedError):
        await async_jk_set_balancer(jk_bms, True)

    assert fake.calls == []
    _assert_restored(jk_bms)


async def test_set_balancer_verify_mismatch(
    jk_bms: JkBMS, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Device ignoring the write is reported; the write is not retried."""
    fake = FakeJk(jk_bms, monkeypatch, balancer=0, follow_writes=False)

    with pytest.raises(JkWriteVerifyError):
        await async_jk_set_balancer(jk_bms, True)

    assert fake.writes == [FRAME_ON]
    _assert_restored(jk_bms)


async def test_set_balancer_write_fails(
    jk_bms: JkBMS, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failing write aborts before read-back and is not retried."""
    fake = FakeJk(jk_bms, monkeypatch, write_exc=BMSTimeoutError("write"))

    with pytest.raises(BMSTimeoutError):
        await async_jk_set_balancer(jk_bms, False)

    assert fake.calls == [(FRAME_OFF, WRITE_HANDLE, False)]
    _assert_restored(jk_bms)


async def test_set_balancer_readback_timeout(
    jk_bms: JkBMS, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Timeout on read-back propagates, still only one write, state restored."""
    fake = FakeJk(jk_bms, monkeypatch, read_exc=TimeoutError("read"))

    with pytest.raises(BMSTimeoutError):
        await async_jk_set_balancer(jk_bms, True)

    assert fake.writes == [FRAME_ON]
    _assert_restored(jk_bms)


async def test_non_jk_bms_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-JK BMS objects are rejected before any BLE traffic."""
    dummy = DummyBMS(
        generate_ble_device("cc:cc:cc:cc:cc:cc", "x", details={"path": None})
    )
    sent: list[object] = []

    async def _record(*args: object, **kwargs: object) -> None:
        sent.append((args, kwargs))

    monkeypatch.setattr(dummy, "_connect", _record)
    monkeypatch.setattr(dummy, "_await_msg", _record)

    with pytest.raises(JkUnsupportedError):
        await async_jk_get_balancer(dummy)
    with pytest.raises(JkUnsupportedError):
        await async_jk_set_balancer(dummy, True)

    assert sent == []
