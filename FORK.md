# About this fork

Fork of [patman15/BMS_BLE-HA](https://github.com/patman15/BMS_BLE-HA) (Apache-2.0, see [LICENSE](LICENSE)), kept in sync with upstream.

## Addition: JK BMS balancer switch

An opt-in switch to turn cell balancing of a JK BMS (JK02_32S protocol, firmware 11 or newer) on or off.

- Disabled by default (entity category *config*); enable it in the entity settings.
- Changes the BMS setting only when you toggle it. Startup and the periodic refresh only send a read request.
- Every write is verified by reading the BMS settings back; a mismatch is reported as an error.
- The state is re-read every 10 minutes, so changes made in the JK app show up.

Status: **experimental, not yet tested on hardware.** Use at your own risk.

## Files changed against upstream

- Modified: `custom_components/bms_ble/__init__.py`, `const.py`, `coordinator.py`, `strings.json`, `translations/en.json`, `translations/de.json`
- New: `custom_components/bms_ble/jk_control.py`, `switch.py`, `tests/test_jk_control.py`, `tests/test_switch.py`, `.github/workflows/gitleaks.yml`, `FORK.md`
