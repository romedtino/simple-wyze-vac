# AGENTS.md

Home Assistant custom integration for Wyze vacuums. Single package:
`custom_components/simple_wyze_vac/` — this IS the deliverable installed via HACS.

## Commands
- Install test deps: `pip install -r requirements.test.txt` (pytest, pytest-homeassistant-custom-component)
- Run all tests: `pytest` (config in `setup.cfg`; always runs with `--cov=custom_components`)
- Single test: `pytest tests/test_init.py::test_async_setup`
- CI: `.github/workflows/tests.yml` runs pyflakes + pytest on Python 3.14;
  `.github/workflows/validate.yml` runs the HACS repo-validation action
  (both on pushes to `main`/`improve-2026` and PRs to `main`).
  Local lint: `pyflakes custom_components tests` — don't trust a green
  pre-commit run as a lint pass (caveat below)

## Gotchas
- **pre-commit doesn't lint the integration.** The black/flake8/bandit hooks have
  HA-Core-template `files:` filters (`^(homeassistant|script|tests)/...`) that never
  match `custom_components/`. Only isort, pyupgrade, codespell, check-json, and mypy
  actually run here. Don't trust a green pre-commit run as a lint pass.
- **`wyze-sdk==2.3.7` in `manifest.json` is intentional.** History (PR #109/#111) shows
  a brief switch to a `romedtino/wyze-sdk` fork for a bbproto fix, reverted when the
  upstream SDK fixed it. Don't reintroduce the fork or bump casually.
- **`_patch_wyze_sdk_ssl()` in `__init__.py` is load-bearing, not cruft.** certifi
  ≥ 2026.04.22 (HA 2026.4 / Python 3.14) distrusts the DigiCert Global Root that
  `api.wyzecam.com` chains to. The patch monkey-patches wyze_sdk's
  `BaseServiceClient._do_request` to verify against the system CA bundle plus a
  downloaded root cert. Removing it breaks cloud auth on modern HA.
- **No polling by default is a design decision**, not a bug — Wyze rate-limits
  integrations. Polling is opt-in via options flow; interval is an `HH:MM:SS` string
  parsed in `vacuum.py`.
- Code uses Python 3.10+ syntax (`list[str]`, `str | None`). The `python_version = 3.7`
  in `setup.cfg` [mypy] is stale — ignore it.

## Architecture
- Entry: `__init__.py::async_setup_entry` — builds a `wyze_sdk.Client`, stores
  credentials + discovered vacuum payloads in `hass.data` (see `const.py` keys),
  then forwards to platforms `vacuum`, `switch`, `camera`, `sensor`.
- `vacuum.py` (`WyzeVac`, StateVacuumEntity) holds all device logic: custom commands
  `update`, `sweep_auto`, `sweep_rooms`, `refresh_token`/`get_new_client`,
  `set_current_map` via `async_send_command`; registers the `sweep_rooms` entity
  service. Room state lives in `SWVRoomManager` (`__init__.py`).
- If you change config-flow fields, keep `strings.json` and
  `translations/en.json` in sync.
- `manifest.json` `version` is the release version (bumped manually per release commit).
