"""JK BMS balancer control."""

# ruff: noqa: SLF001
# pylint: disable=protected-access
# aiobmsble exposes no public write API; direct attribute access is intentional.
from collections.abc import Awaitable, Callable
from typing import Final

from aiobmsble.basebms import BaseBMS
from aiobmsble.bms.jikong_bms import BMS as JikongBMS

from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN

JK_REG_BALANCER: Final[int] = 0x1F
JK_FRAME_SETTINGS: Final[int] = 0x01
JK_POS_BALANCER: Final[int] = 126
JK_MIN_SW: Final[int] = 11
JK_CMD_CELL_INFO: Final[int] = 0x96


class JkUnsupportedError(HomeAssistantError):
    """Raised when the BMS does not support balancer control."""

    def __init__(self) -> None:
        """Initialize with translation key."""
        super().__init__(
            translation_domain=DOMAIN, translation_key="balancer_unsupported"
        )


class JkWriteVerifyError(HomeAssistantError):
    """Raised when balancer write verification fails."""

    def __init__(self) -> None:
        """Initialize with translation key."""
        super().__init__(
            translation_domain=DOMAIN, translation_key="balancer_verify_failed"
        )


def _as_jk(bms: BaseBMS) -> JikongBMS:
    """Convert BaseBMS to JikongBMS, raising if not supported."""
    if not isinstance(bms, JikongBMS):
        raise JkUnsupportedError
    return bms


def is_jk_bms(bms: BaseBMS) -> bool:
    """Check if the BMS is a Jikong model."""
    return isinstance(bms, JikongBMS)


async def _jk_balancer_operation(
    bms: JikongBMS, operation: Callable[[JikongBMS], Awaitable[bool]]
) -> bool:
    """Run a balancer operation under the BMS lock and restore driver state."""
    async with bms._op_lock, bms._translate_errors():
        await bms._connect()
        if bms._sw_version < JK_MIN_SW:
            raise JkUnsupportedError
        try:
            return await operation(bms)
        finally:
            bms._valid_reply = 0x02
            bms._msg_event.clear()


async def async_jk_get_balancer(bms: BaseBMS) -> bool:
    """Read the balancer state from the BMS."""
    bms = _as_jk(bms)

    async def _get_op(bms_inner: JikongBMS) -> bool:
        bms_inner._valid_reply = JK_FRAME_SETTINGS
        await bms_inner._await_msg(
            JikongBMS._cmd(JK_CMD_CELL_INFO), char=bms_inner._char_write_handle
        )
        return bool(bms_inner._msg[JK_POS_BALANCER])

    return await _jk_balancer_operation(bms, _get_op)


async def async_jk_set_balancer(bms: BaseBMS, on: bool) -> bool:
    """Set the balancer state on the BMS."""
    bms = _as_jk(bms)

    async def _set_op(bms_inner: JikongBMS) -> bool:
        # One write request without waiting for notify (no retry here; the
        # library may repeat it once with the other write mode on a BLE error)
        await bms_inner._await_msg(
            JikongBMS._cmd(JK_REG_BALANCER, (1 if on else 0).to_bytes(4, "little")),
            char=bms_inner._char_write_handle,
            await_notify=False,
        )
        # Read back like async_jk_get_balancer (settings frame, byte 126)
        bms_inner._valid_reply = JK_FRAME_SETTINGS
        await bms_inner._await_msg(
            JikongBMS._cmd(JK_CMD_CELL_INFO), char=bms_inner._char_write_handle
        )
        read_back = bool(bms_inner._msg[JK_POS_BALANCER])
        if read_back != on:
            raise JkWriteVerifyError
        return read_back

    return await _jk_balancer_operation(bms, _set_op)
