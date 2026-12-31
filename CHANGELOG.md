# Changelog

## 0.4.1, 2026-12-31

- When Home Assistant can't write to its storage folder, a sync still reports its runs, and a reload or removal needs no restart. Home Assistant 2027.1 raises this error; earlier releases only log it.
- Changing an entity's ID no longer removes the entity and adds it again. Home Assistant asks integrations to support this before 2027.11.
- README: toothbrush-card supports `quip_ble` from the regular release `v0.41.0`.
- docs/02: bytes 10 to 15 of the older brush's advert differ between the two brushes observed, so they don't mark the model.
- The tests with a real Home Assistant also pass on the beta of 2027.1. Not run on a brush.

## 0.4.0, 2026-12-25

- The older quip Smart brush (Nordic nRF52, firmware 1.x) is recognized. It gets two entities, Sessions stored on brush and Signal strength, and is never connected to. Earlier releases read its adverts as Rev Smart ones and showed a made-up battery level, activation count and firmware. Those values are cleared when it is next heard after the update, and the entities this brush can't fill are removed once its session count has been heard to go up by one. A count whose last byte is 0 or 1 (256 or 257, for example) is the exception: it never removes the entities, and if it is the first one heard after the update, the made-up values stay until the entities are removed (docs/02 section 5).
- A quip brush with an unlisted hardware tuple keeps its entities when its advert also fits the older brush's layout. It keeps its readings too while the last advert byte is one of the two flags seen on a Rev Smart (docs/02 section 5). No such brush is known.
- An older brush reloads once, also when Home Assistant can't write to its storage folder. Adverts from it in any other layout are ignored.
- The changes for the older brush were tested with made-up adverts on Home Assistant 2026.11.3 and 2026.12.3, not on a brush.
- `tools/quip_ble_probe.py` also scrubs the older brush's adverts: its ID and the bytes that never change are replaced. It no longer prints a made-up battery level for them.
- README: the install steps start with a search for quip Smart Toothbrush in the Marketplace, now that the catalog lists it. Both Marketplace buttons use the same link.

## 0.3.1, 2026-12-12

- Last session duration is left empty when the newest stored run has no valid start time, the same as Last session.
- README: [mtheli/toothbrush-card](https://github.com/mtheli/toothbrush-card) supports `quip_ble` from `v0.41.0-beta.3`.

## 0.3.0, 2026-12-10

- New `quip_ble.get_sessions` action and Session history sensor, so dashboard cards can show a week of brushing sessions. Both read the runs already stored in Home Assistant; nothing extra connects to the brush.
- Home Assistant now keeps up to 240 runs.

## 0.2.2, 2026-12-10

- The brand icon is in the repository, so Home Assistant and the Marketplace show it.
- Marketplace install steps for Home Assistant 2026.11 and later.

## 0.2.1, 2026-12-10

First tagged release, so HACS shows a version and offers updates.

- Local Bluetooth integration for the quip Rev Smart toothbrush: battery, last session and its length, sessions today, a streak, four zone times, a Sync now button and an event for each run. It needs no quip account and no cloud.
- Auto-sync through an ESPHome Bluetooth proxy is verified on hardware.
- Install with the one-click HACS button in the README.
