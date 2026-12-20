# Simple Wyze Vacuum for Home Assistant

[![Tests](https://github.com/romedtino/simple-wyze-vac/actions/workflows/tests.yml/badge.svg)](https://github.com/romedtino/simple-wyze-vac/actions/workflows/tests.yml)
[![Validate](https://github.com/romedtino/simple-wyze-vac/actions/workflows/validate.yml/badge.svg)](https://github.com/romedtino/simple-wyze-vac/actions/workflows/validate.yml)

- [Simple Wyze Vacuum for Home Assistant](#simple-wyze-vacuum-for-home-assistant)
  * [General](#general)
  * [What's new in 2.0.0](#whats-new-in-200)
  * [Prerequisites](#prerequisites)
  * [Installation](#installation)
  * [Supported features](#supported-features)
  * [Entities](#entities)
  * [Authentication](#authentication)
  * [Cleaning rooms (areas)](#cleaning-rooms-areas)
  * [Fan speed](#fan-speed)
  * [Maps](#maps)
  * [Vacuum attributes](#vacuum-attributes)
  * [Polling](#polling)
  * [Upgrading from 1.x](#upgrading-from-1x)
  * [Implementing vacuum-card](#implementing-vacuum-card)
  * [TOTP](#totp)
  * [Development](#development)
  * [Shoutouts](#shoutouts)

## General

Simple implementation of the Wyze Vacuum right into Home Assistant. Requires
Home Assistant **2026.3** or newer.

**NOTE**

By default, this integration **DOES NOT** automatically update your vacuum
entity. This is due to Wyze applying a rate limit on integrations. For more
details you can read the [reddit thread
here](https://www.reddit.com/r/wyzecam/comments/p6bgj2/wyze_rate_limiting_requests_wyzeapi_likely_will/).
The vacuum refreshes after every command and on Home Assistant start, and you
can enable optional [polling](#polling) through the options flow.

## What's new in 2.0.0

- **Room cleaning via Home Assistant areas.** The vacuum now reports Wyze map
  rooms as native [vacuum
  segments](https://www.home-assistant.io/integrations/vacuum/#segments). Map
  them to HA areas once, then clean rooms with the standard
  `vacuum.clean_area` service, the vacuum UI, or voice assistants. The old
  `sweep_rooms` service and room toggle switches are gone.
- **Authentication that just works.** Session tokens are persisted and
  refreshed automatically; commands recover silently when Wyze rotates
  tokens, and a full password re-login only happens as a last resort. See
  [Authentication](#authentication).
- **Map camera that stays current.** The map image is downloaded on every
  coordinator update and served from a local file, so the camera entity never
  shows a stale map.
- **Repair issue on map changes.** If the vacuum's rooms change after you
  mapped them to areas, Home Assistant raises a repair issue so you can
  re-map.
- **Coordinator-based updates.** Status, maps, map images and last-clean
  records are fetched through a single data coordinator shared by all
  entities.

## Prerequisites

- Home Assistant 2026.3 or newer
- [HACS](https://hacs.xyz/) installed in Home Assistant
- Wyze account (either with 2FA disabled or TOTP authentication set up — note
  this is NOT the same thing as the 6-digit code from your authenticator app;
  see [TOTP](#totp))
- A Wyze Developer API key pair: generate one at the [Wyze Developer
  Page](https://developer-api-console.wyze.com/#/apikey/view) to receive a
  `key_id` and an `api_key`

## Installation

1. On Home Assistant go to HACS -> Integration
2. Click menu on the top right
3. Click on custom repositories
4. Add https://github.com/romedtino/simple-wyze-vac as an Integration
5. Install/Add simple-wyze-vac
6. Restart Home Assistant
7. Navigate to `Settings` -> `Devices & Services`
8. Click `ADD INTEGRATION` on the bottom right
9. Select `Simple Wyze Vac`
10. Enter your `username`, `password`, `key_id` and `api_key` (optionally the
    TOTP Base32 key, see [TOTP](#totp))

If it all worked out, you should now have a Wyze vacuum device with its
entities.

## Supported features

- Start / resume cleaning
- Stop and pause (Wyze robots cannot halt in place — **stop** pauses the
  current clean so it can be resumed)
- Return to base
- Fan speed control (`Quiet`, `Standard`, `Strong`)
- Room cleaning via HA areas ([segments](#cleaning-rooms-areas))
- Battery level sensor
- Camera entity showing the latest vacuum map
- Consumable lifespan sensors (filter, main brush, side brush)
- Last clean stats (size, duration, timestamp)
- Map switching (`set_current_map` service)
- TOTP two-factor authentication
- Optional [polling](#polling)

## Entities

Each Wyze vacuum gets one device with:

| Entity | Description |
| ------ | ----------- |
| `vacuum.<name>` | The vacuum itself |
| `sensor.<name>_battery` | Battery level (%) |
| `sensor.<name>_filter` | Filter service life left (hours) |
| `sensor.<name>_main_brush` | Main brush service life left (hours) |
| `sensor.<name>_side_brush` | Side brush service life left (hours) |
| `camera.<name>_map` | Latest map image, refreshed on every update |

## Authentication

The integration keeps a Wyze cloud session alive with the least amount of
login traffic Wyze allows:

1. **Stored access token** is reused on start-up.
2. If it is rejected, the stored **refresh token** is used to mint a new
   access token.
3. Only if that fails too does the integration fall back to a full
   email/password login.

Tokens obtained at any step are written back to the config entry, so
restarting Home Assistant usually never triggers a fresh login (Wyze
rate-limits those).

At runtime, if a command or a status fetch hits an expired session, the
integration recovers silently (token refresh, then re-login) and retries the
command once. Only when recovery fully fails does Home Assistant ask you to
re-enter your password through the standard reauthentication flow.

## Cleaning rooms (areas)

Wyze map rooms are exposed as native vacuum **segments**. To clean specific
rooms:

1. Map the Wyze rooms to your Home Assistant areas. The vacuum integration
   provides a segment-to-area mapping dialog — it is offered the first time
   you use area cleaning, and again whenever the segments change.
2. Clean rooms with the standard service:

```yaml
service: vacuum.clean_area
target:
  entity_id: vacuum.your_vacuum_name_here
data:
  cleaning_area_id:
    - kitchen
    - living_room
```

Or use the vacuum card / UI buttons the core integration provides for area
cleaning.

If the vacuum's rooms change later (you add or rename rooms in the Wyze app),
Home Assistant raises a **repair issue** so you can re-map the areas.

## Fan speed

Options are `Quiet`, `Standard` and `Strong`.

```yaml
service: vacuum.set_fan_speed
data:
  fan_speed: Strong
target:
  entity_id: vacuum.your_vacuum_name_here
```

## Maps

Multi-map vacuums are supported. The vacuum entity exposes a `maps` attribute
listing all maps (`id`, `name`, `current`). Switch the active map with:

```yaml
service: simple_wyze_vac.set_current_map
data:
  map_id: 2
target:
  entity_id: vacuum.your_vacuum_name_here
```

The `camera.<name>_map` entity always shows the image of the *current* map as
downloaded by the latest update.

## Consumable sensors

Each vacuum gets three sensors reporting the remaining service life in
hours: `sensor.<name>_filter`, `sensor.<name>_main_brush` and
`sensor.<name>_side_brush`. Wyze tracks usage hours; the remaining life
is derived from the SDK's service-life table (filter 150 h, main brush
300 h, side brush 200 h). Resetting a part in the Wyze app zeroes its
usage counter, and the sensor value jumps back up accordingly.

A typical reminder automation:

```yaml
automation:
  - triggers:
      - trigger: numeric_state
        entity_id:
          - sensor.theovac_filter
          - sensor.theovac_main_brush
          - sensor.theovac_side_brush
        below: 10
    actions:
      - action: notify.notify
        data:
          message: >-
            {{ trigger.to_state.attributes.friendly_name }} is down to
            {{ trigger.to_state.state }} hours of service life.
```

## Vacuum attributes

The vacuum entity exposes:

- `last_clean_size` — size of the last clean (sq.ft.)
- `last_clean_duration` — duration of the last clean (minutes)
- `last_cleaned` — start timestamp of the last clean
- `maps` — available maps (see [Maps](#maps))

Sweep records are only re-fetched when a clean finishes, to keep Wyze API
calls low.

## Polling

To enable polling:

1. Navigate to the Simple Wyze Vac page under `Settings` -> `Devices &
   Services`
2. Select `Configure`
3. Check `Enable periodic polling of the vacuum status` and provide the
   interval. The interval value is in `HH:MM:SS` format; for example
   `00:01:00` would poll every 1 minute. The default is `04:00:00`.
4. Optionally set `Polling interval while cleaning`. While the vacuum is
   cleaning, returning or paused, the integration polls this often instead,
   then drops back to the normal interval once it docks. The default is
   `00:01:00`, and the minimum is `00:00:30`.

When polling is disabled (the default), the vacuum only refreshes after
commands and Home Assistant restarts.

## Upgrading from 1.x

Three 1.x features changed in 2.0.0:

- **Room toggle switches** (`switch.swv_*`) — removed; replaced by vacuum
  segments + HA areas (see [Cleaning rooms](#cleaning-rooms-areas)).
- **`simple_wyze_vac.sweep_rooms` service** — removed; replaced by
  `vacuum.clean_area`.
- **Consumable attributes** (`filter`, `main_brush`, `side_brush`) — moved
  to dedicated sensor entities so they can be graphed and automated on.

If you had automations using the switches or the service, rewrite them with
`vacuum.clean_area` and area IDs. Existing config entries keep working
as-is; you will need to map your rooms to areas once after upgrading.

## Implementing vacuum-card

There's a lovely Lovelace vacuum-card
[here](https://github.com/denysdovhan/vacuum-card) in which you can implement
your vacuum like so:

```yaml
type: custom:vacuum-card
entity: vacuum.theovac
image: default
show_toolbar: true
show_status: true
show_name: true
compact_view: false
stats:
    default:
      - entity_id: sensor.theovac_filter
        unit: hours
        subtitle: Filter
      - entity_id: sensor.theovac_side_brush
        unit: hours
        subtitle: Side brush
      - entity_id: sensor.theovac_main_brush
        unit: hours
        subtitle: Main brush
```

### Adding map to vacuum card

With the exposed camera entity you can show the last sweep map in your
vacuum-card:

```yaml
map: camera.wyze_vacuum_map
```

**TIP** - Wrap your vacuum card in a 'conditional' card and use the vacuum
state of 'docked' to test if it is docked and undocked. This way, you can
still have the vacuum logo and not the map when the vacuum is not running.

## TOTP

`wyze_sdk` implements support for using TOTP (Time-Based One-Time Password),
specifically [mintotp](https://github.com/susam/mintotp) which works great!

### How to set up TOTP

1. If you already have 2FA setup on your Wyze account you will have to
   re-apply it. If you already have Simple Wyze Vac integrated, you will have
   to remove it and re-add it.
   1. To remove it, navigate to the Wyze app and go -
      `Accounts -> Security -> Two-Factor Authentication` and remove
      verification
2. Back in `Accounts -> Security -> Two-Factor Authentication`, select
   Verification by Authenticator app.
3. Read the instructions from Wyze BUT make sure to copy and KEEP the value
   in step 3. This is your Base32 SECRET used to generate TOTP.
4. Go ahead and set up your TOTP on the authenticator of your choosing.
5. Re-add `Simple Wyze Vac` under `Add Integration` of Home Assistant.
6. Enter your `username`, `password`, `key_id`, `api_key` and for TOTP, copy
   the Base32 SECRET you got from the Wyze app
7. `Submit` and you should now be authenticated with 2FA enabled!

## Development

Ways to test changes without touching a production instance:

- **Automated tests** — `pip install -r requirements.test.txt`, then
  `pytest`. The suite covers the config flow, the auth ladder, the
  coordinator and the vacuum entity (including end-to-end service calls).
- **CI** — GitHub Actions runs pyflakes and pytest
  (`.github/workflows/tests.yml`) and HACS repository validation
  (`.github/workflows/validate.yml`) on pushes and pull requests.
- **Sandbox Home Assistant instance** — `docker compose up -d` (or
  `podman-compose up -d`) starts Home Assistant in a container with this
  repository's integration mounted read-only, in its own config directory
  (`./config`, git-ignored). Open http://localhost:8123, run onboarding,
  and add *Simple Wyze Vac*. Edit code, then `docker compose restart` to
  pick changes up. See the comments in `docker-compose.yml`.

## Shoutouts

- [@shauntarves/wyze-sdk](https://github.com/shauntarves/wyze-sdk) - This
  would not be possible without this awesomesauce
- [aarongodfrey](https://aarongodfrey.dev/home%20automation/building_a_home_assistant_custom_component_part_1/) -
  Helped figuring out what in the world I am doing
- [Samuel](https://blog.thestaticturtle.fr/creating-a-custom-component-for-homeassistant/) -
  More info on how custom components work
- [markdown-toc](http://ecotrust-canada.github.io/markdown-toc/) - For
  markdown TOC generator
