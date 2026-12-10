# 03: Integration design

This note describes how `custom_components/quip_ble/` uses the protocol in docs/02. The README lists the entities and options.

## Passive values

Every advert with company ID 0x07F8 updates battery and the lifetime motor activation counter. A battery change of 1 point from an advert is ignored, because advert battery moves by a point or so within one wake. The battery read during a sync is taken as is.

## When a sync runs

A sync needs a fresh advert (at most 12 seconds old) from hardware tuple `06 01 02`. Then it runs when:

- the brush has never been synced, or
- the motor counter differs from the value at the last complete sync, or
- a sync is armed: the Sync now button was pressed while the brush slept, or the last sync left runs on the brush.

Attempts are at least the minimum interval apart (60 seconds by default, 15 seconds for an armed sync). If a passive-only adapter hears a wake before any connectable ESPHome proxy does, `sync_pending` is armed without stamping the attempt timer so the proxy's connectable advert 1 second later starts the sync immediately. Both a passive (`connectable=False`) and an active (`connectable=True`) callback are registered so Home Assistant does not deduplicate away the first connectable proxy sight. After failed attempts in a row the wait grows to 1 minute, 5 minutes, 30 minutes, then 6 hours. A success or a button press resets it. The Last sync sensor shows the failure count and the next allowed attempt.

## One sync

One connection at a time, 2 connect attempts, a 30 second cap on the session, and a disconnect in a `finally` block with its own 5 second cap.

1. Get time. Set the brush clock only when the host clock is after 2020 and the brush is more than 30 seconds off.
2. Get status (stored run count, newest run time) and battery.
3. Fetch runs, 2 per request (the only size captured). Each reply must hold exactly the runs asked for, in order, or the sync fails and the cursor stays.
   - First sync: the newest 30 runs only.
   - Later syncs: oldest first from the cursor, at most 30 runs per connection. The run at the cursor is fetched again in the first request. The cursor moves to the last run fetched. If runs remain, the sync stays armed and the next wake continues.
   - Fewer stored runs than the cursor, or a different run at the cursor: the memory was cleared. The newest 30 runs are fetched again and duplicates are dropped by (run index, start time).
   - No new run index but a newest run time later than any known run: the newest 4 runs are fetched again and deduplicated.

## Persistence and events

The Store keeps the cursor, up to 240 runs, per-day counts for 400 days, the qualifying total and the armed flag. Past 240 runs the oldest are dropped in a batch, down to 200. Every run that is new to the Store fires `quip_ble_brush_run`. Today counts and the streak are recomputed at local midnight.

## Stored sessions

`quip_ble.get_sessions` and the Session history sensor list the stored runs that have a start on a set brush clock, in the shape the Philips Sonicare BLE integration's `get_sessions` uses (`session_id`, `started_at`, `duration`, `routine_length`, `intensity`), so toothbrush-card's week view can ask either one the same way. Both read the Store only and never connect. The action is registered with the first entry that loads and removed with the last one, because `__init__.py` keeps its Home Assistant imports inside functions and so has no `CONFIG_SCHEMA` for `async_setup`. The sensor's state is how many such runs are held, and the card reloads its week when it changes; the batch drop above keeps it changing on every sync that adds a run, where dropping one run per new run would leave it standing at 240. The over-pressure-or-idle time is never sent as `pressure_seconds`, and the zones keep their own name: they are orientation buckets (docs/02), not places in the mouth.

## Not verified on hardware

Replies of more than 2 runs, the brush's run capacity, and the meaning of advert flag `0x01` (docs/02). A connection during pairing mode may make the brush buzz.

Auto-sync through an ESPHome Bluetooth proxy was verified on 2026-12-10 (Home Assistant 2026.11.3, local adapter turned off): the proxy heard the new activation count, the integration connected through it, read one new run and disconnected 7 seconds later.
