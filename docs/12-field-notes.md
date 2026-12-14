# 12 — Field Notes

What the reference hardware actually reports, captured from the owner's printer rather than
inferred from documentation. Everything below is a measurement with a date on it.

The point of this document is that [01 §1.6](01-vision.md) is answered with evidence, and
that Phase 2 is written against payloads somebody looked at.

---

## 2026-08-02 — First connection

**Hardware.** Bambu Lab A1 with AMS Lite (reported as `AMS 1`). The serial is written here as
`<SERIAL>`: it identifies one person's machine and adds nothing a reader needs, because every
rule below is about the *shape* of what the printer reports, never about which printer reported
it. Discovery resolves entities through the registry, so no code matches on a serial either.
Home Assistant 2026.7.4 on HAOS. `ha-bambulab` v2.2.22.

**Connection mode: hybrid.** Authenticated against Bambu Cloud, with
*"connect directly to the printer MQTT"* enabled. `sensor.…_modo_de_conexion_mqtt` reads
`local`.

This matters and it was not the first choice. The design originally assumed LAN mode, which
on a Bambu printer **disables the cloud** — and that breaks sending jobs from Bambu Handy and
from Bambu Studio, which is how the owner actually uses the machine. Recommending it was a
mistake: it weighed architectural independence above the owner's daily workflow.

The hybrid mode is better on both counts. Job state and `ams_mapping` arrive over the local
network, so a Bambu outage does not blind us; the cloud session stays alive, so the print
history — which is where the per-tray weights live — remains available. Nothing on the
printer had to be changed.

> **Never ask the user to enable LAN mode on the printer.** It is not a connection setting,
> it is a cloud kill switch.

---

## The founding premise, confirmed

All four trays, including ones visibly used:

```
Tray 1   Bambu PLA Basic   #5E43B7FF   tag 3C45C3DB00000100   remain: 100   remain_enabled: true
Tray 2   Bambu PLA Basic   #00B1B7FF   tag 3CDDA20200000100   remain: 100   remain_enabled: true
Tray 3   Bambu PLA Basic   #000000FF   tag 0000000000000000   remain: 100   remain_enabled: true
Tray 4   Bambu PLA Basic   #FFFFFFFF   tag AC87546600000100   remain: 100   remain_enabled: true
```

**`remain` reads 100 on every tray**, with `remain_enabled` true. The field exists, claims to
be active, and is useless. [01 §1.1](01-vision.md) argued this from documentation and bug
reports; it is now a measurement on the reference machine.

Software accounting is not one option among several. Confirmed.

### Two details worth carrying into Phase 2

**Colour arrives as `RRGGBBAA`** — `#5E43B7FF`. Exactly the storage format
[02 §2.2](02-domain-model.md) chose, so there is no lossy conversion at the boundary. The
leading `#` is present and `Colour.parse` already strips it.

**A spool can have no readable tag.** Tray 3 reports `tag_uid: 0000000000000000` and
`tray_weight: "0"` — a third-party or refilled spool. The tagged trays report their real
figure (`"1000"`), which auto-registration opens the balance with; `"0"` is the tag
declining to say, so it is read as absent and the configured default stands in. Note this
is the reel's weight when **new** — the only thing the tag can know, since `remain` above
is useless and the printer has no scale.

The property belongs to the **spool, not the tray**. A tray is a position; the tag travels
with the reel. Put a Bambu spool in tray 3 tomorrow and it reads fine. This distinction is
not pedantic: automatic recognition follows the spool, so "tray 3 is untagged" would be a
statement that stops being true the moment somebody swaps a reel.

`0000000000000000` must be treated as **absent**, not as a tag value. Sixteen zeros is not an
identity, and matching on it would merge every untagged spool the owner ever buys into one.

---

## Q4 — partially answered, and not yet conclusive

The question: do the per-tray weight figures actually populate?

Captured immediately after connecting, with the previous job already `finish`:

```
sensor.…_peso_de_la_impresion        state: 40.51 g      ← populated
                                     attributes: none    ← no per-tray breakdown
sensor.…_estado_de_la_impresion      state: finish
sensor.…_archivo_gcode_descargado    "381189-Rails for a shelf….gcode"
```

**The total populates.** That is more than the LAN-mode failure reports
([greghesp/ha-bambulab#959](https://github.com/greghesp/ha-bambulab/issues/959)) suggested we
might get, and it comes from the cloud task data rather than an FTP fetch.

**The per-tray breakdown is empty — and that proves nothing yet.** That job finished *before*
the integration existed. `get_print_weights` reads `_ams_print_weights`, which is per-job
state populated while the integration is watching. It never had the chance.

**Q4 stays open.** It closes when a print runs start-to-finish with the integration
connected and the attributes are read again. Until then, no decision that depends on
automatic deduction may be frozen.

*(Closed the next day — see [2026-08-03](#2026-08-03--q4-closed-per-tray-weights-populate) below.)*

---

## Entity names, as actually created

The instance runs in Spanish, so entity ids are localised. Phase 2 must **not** match on
these strings — it resolves entities through the device registry and the integration's own
`unique_id`s, or it breaks for every user who is not running Spanish.

Recorded here as evidence of shape, not as selectors:

| Purpose | Entity on this instance |
|---|---|
| Per-tray filament | `sensor.a1_<serial>_ams_1_bandeja_1` … `_bandeja_4` |
| Per-job weight | `sensor.a1_<serial>_peso_de_la_impresion` |
| Job state | `sensor.a1_<serial>_estado_de_la_impresion` |
| Current / total layer | `sensor.a1_<serial>_capa_actual`, `_cantidad_total_de_capas` |
| Progress | `sensor.a1_<serial>_progreso_de_la_impresion` |
| Sliced file | `sensor.a1_<serial>_archivo_gcode_descargado` |
| Active tray | `sensor.a1_<serial>_bandeja_activa` |
| External spool | `sensor.a1_<serial>_externalspool_bobina_externa` |
| Connection mode | `sensor.a1_<serial>_modo_de_conexion_mqtt` |
| Online | `binary_sensor.a1_<serial>_en_linea` |
| Print error | `binary_sensor.a1_<serial>_error_de_la_impresion` |

Tray attribute shape, verified:

```
active, empty, slot, name, type, color, cols[], filament_id,
tag_uid, tray_uuid, tray_weight, remain, remain_enabled,
nozzle_temp_min, nozzle_temp_max, bed_temp, dry_temp, dry_time, k_value
```

---

## Inventory as loaded

Four spools registered and mounted, one per tray, from the tray data above. Opening weights
are **1000 g placeholders, not measurements** — the owner reconciles each against a kitchen
scale, and that reconciliation is the first real number in the ledger.

Every one starts at `HIGH` confidence, which is correct per [02 §2.6](02-domain-model.md):
the opening balance is a human-confirmed anchor. It degrades as consumption accumulates.

---

## 2026-08-03 — Q4 closed: per-tray weights populate

A print ran start to finish with the integration connected — the condition the
2026-08-02 entry named. Captured off the weight sensor at the moment the job finished:

```
sensor.…_peso_de_la_impresion   state: 296.56                          ← total, grams
                                attributes: {"AMS 1 Tray 4": 296.56}   ← per-tray breakdown
```

**The per-tray breakdown populates, and in exactly the `AMS 1 Tray n` key format the
gateway already translates.** One tray loaded, one key reported, total and tray figure in
agreement. This is the measurement the 2026-08-02 capture could not make: that job had
finished before the integration existed, so `_ams_print_weights` never had the chance to
fill.

**The attributes flicker.** An adjacent recorder row from the same window carried **no
tray key at all** — the same sensor, breakdown present at the event and absent moments
away. Two consequences, both already designed for:

- **Capture at event time, confirmed.** The gateway reads the sensor when the lifecycle
  event fires, not on a poll — a reading taken off-beat can land in a gap and report
  nothing while the figure exists.
  > **Superseded on 2026-08-08.** This conclusion was drawn from a single adjacent row
  > and it is wrong: the event time *is* off-beat, because the gap it can land in is
  > every moment between two republishes. See the 2026-08-08 entry below.
- **The missing-figure branch is load-bearing, not theoretical.** A finish can still
  arrive figureless, and [04 UC-04](04-use-cases.md) step 2 — review, never zero — is
  the branch that catches it. Built alongside the happy path, exactly as
  [13](13-phase-2-brief.md) demanded.

**Verdict: per-tray weights populate at event time; UC-04 built as designed.** The
anonymised capture lives in `tests/fixtures/bambu/print_sensors_finished.json`, and the
translation is fixture-tested rather than believed, same as every other shape here.

> **Half of this verdict was superseded on 2026-08-08.** *Per-tray weights populate* holds
> and the fixture is still the reference shape. *At event time* does not: three hours of
> recorder history showed the figure is readable only between republishes, and never yet
> at the moment a job starts. The entry below has the measurements and what they cost.

---

## 2026-08-08 — The per-tray figure cannot be sampled at an instant

Read out of the recorder database on the live instance, over one day of ordinary printing.
This entry supersedes half of the 2026-08-03 verdict above, and it is the measurement that
turned three silently wrong charges into a fix.

**The sensor is republished in bursts, and each burst is a pair of opposite shapes.**
`sensor.…_peso_de_la_impresion` was rewritten about eight times across the three hours of
one 220-layer print (08:42:43, 08:43:27, 09:29:49, 09:32:53, 10:50:51, 11:18:47, 11:44:13
and neighbours). Within a burst, two consecutive rows land **one to four seconds apart**
with the **state value unchanged** and the attributes disagreeing:

```
A   state: 93.71   attributes: {"AMS 1 Tray 1": 31.33, "AMS 1 Tray 3": 62.38, …}
B   state: 93.71   attributes: {state_class, unit_of_measurement, device_class, friendly_name}
```

Shape B carries **no tray key at all**. It is not a correction and it is not a spool that
emptied — it is the same figure, republished without its breakdown. The one-to-four-second
figure is the gap *inside* a pair, never the cadence between bursts; a reader who confuses
the two will conclude the sensor is nearly always fresh, and it is nearly always stale.

**The start event fires before the sensor knows about the job.** A print that began at
13:49 saw its weight sensor update at **13:49:45**. Nothing was republished between
11:44:17 and that moment. So the attributes standing there when `event_print_started`
arrives describe the *previous* print, in full and plausibly.

**What that cost, in the ledger, on real jobs.**

| Observed | Recorded | Why |
| --- | --- | --- |
| 937-layer print | charged 2.1 g | the start captured the previous job's plan, and the ending had no figure to overrule it |
| 220-layer two-colour print, Tray 1 31.33 g + Tray 3 62.38 g | charged nothing | both captures happened to read shape B |
| job running now, AMS 1 Tray 2 / 248.41 g | recorded tray 1 / 12.24 g | a stale plan, on the wrong tray, pointing at the wrong spool |

**Consequences, now built.** The gateway *follows* the sensor by state change and keeps the
last reading that actually carried tray keys; shape B and an unavailable sensor are
non-observations that never overwrite a good one. A start **discards** the held reading, so
no job can inherit its predecessor's. An ending is charged with the last reading seen during
that job — or, when this process was not alive to watch the job begin (a reload, a restart
mid-print), with a live read of the sensor, which by then has been updated during this job.
An ending whose start *was* watched and which saw no republish reports no usage, and
[04 UC-04](04-use-cases.md) step 2 sends it to review rather than inventing a figure.

**Not used, and still not:** `remain` reads 100 on every tray of this machine, as recorded
at the top of this file. Nothing above is an estimate — the figure is the slicer's plan for
the job, which the owner has accepted as the automatic charge, correctable afterwards
through the void, reassign and adjust paths that already exist.

---

## 2026-08-08 — The bus event is not delivered when it matters most

The same afternoon, further down the same failure. The per-tray fix above closed the *wrong
figure* hole; this is the *no figure at all* hole underneath it, and it cost 248.41 g.

**What happened.** A seven-hour print started at 13:49:21 UTC and finished. The status sensor
recorded it:

| UTC | `print_status` |
| --- | --- |
| 20:59:14 | `offline` |
| 21:08:13 | `unavailable` |
| 21:12:29 | `finish` |

The ledger never heard. Its row stayed `RUNNING` with `consumption_recorded = 0` until the
integration was restarted hours later.

**Why.** The recorder's `events` table holds every `bambu_lab_event` this instance ever saw,
unfiltered — `recorder:` carries only `purge_keep_days: 60`. The last one that day is
`event_print_started` at 13:49:21. **No terminal event was ever fired.** Upstream's own
source says why (`pybambu/models.py`):

```python
if (
    previous_gcode_state != "unknown"
    and previous_gcode_state != "FINISH"
    and self.gcode_state == "FINISH"
):
    self._client.callback("event_print_finished")
```

`gcode_state` is initialised to `"unknown"`, so a connection that resets across the ending
suppresses the callback. The guard is deliberate — it stops spurious events at startup — and
its cost lands squarely on the one moment this ledger charges money.

**How rare is it.** Not rare, and that is the point. Every one of the 25 closed jobs in the
ledger between 08-04 and 08-08 correlates to a bus event at the same second: 25 endings, 25
events, no exceptions. The mechanism had never failed. What failed was the timing — the
sensor went `unavailable` seven times in those five days, and only this one landed on an
ending. The other six fell overnight with nothing finishing.

**Consequence, now built.** A second, independent ending path reads the status sensor:
`finish` and `failed` only, never `offline` or `pause`, which are facts about the connection
and the machine rather than about the job. Two shapes of it — the *transition*, watched live,
and the *level*, read once by a startup pass for the machine that stopped while nothing was
listening.

**An inferred ending may only close a job, never open one**, and that limit is the whole
safety argument: an idle machine rests in `finish` for hours, and it bounced
`finish → offline → finish` five times in the ten minutes after this print stopped. A path
that trusted the level would mint a phantom print on every restart and every dropout, and
charge the last plan again each time.

**And the second signal must not charge twice.** Both routes report a healthy ending within
the same second; whichever loses the race arrives to find no `RUNNING` row, which is exactly
the shape of the restart-mid-print case that opens a new row. `consumption_recorded` does not
cover it — that flag guards a *row*, and the duplicate is a different row. So an ending is
also refused when the machine's newest job is terminal, carries the same name, and stopped
within five minutes.

## 2026-08-11 — The start is not delivered either, and a print went unrecorded

The mirror of the entry above, found by asking why the ledger had stopped agreeing with the
machine. It had not stopped working. It had never been able to see this case at all.

**What was measured.** At 22:57 local the reference machine was 68 % through a 291.42 g
print — `2585574-0.28mm layer, 2 walls, 15% infill.gcode`, progress climbing once a
minute — and `filament_ledger.db` held **no row for it**. The newest job in the ledger had
ended at 2026-08-10T22:38:59Z. Nothing was open. Nothing was pending.

The recorder says what happened:

```
22:38:28  estado_de_la_impresion  unavailable
22:38:40  estado_de_la_impresion  running
22:46:33  (Home Assistant restarts)
```

A 12.3-second dropout, and the machine returned already printing. No `event_print_started`
was ever fired.

**Why.** `pybambu` guards the start with the same `previous_gcode_state != "unknown"` it
guards the finish with, and a reconnection resets exactly that. Everything the 08-08 entry
says about the ending is true of the start, word for word — it had simply never been looked
for, because a missed ending leaves a visible open row and a missed start leaves nothing at
all.

**And a missed start is the more expensive of the two.** With no `RUNNING` row, the ending —
whenever it arrives, by whichever path — finds nothing to close and is discarded as an
inference about a print already recorded. The whole job disappears: no row, no deduction, no
review, no trace. The `MANUAL_ADJUSTMENT` of −248.41 g dated 2026-08-08 in the reference
ledger is this hole, paid for by hand.

**The scale of the dropouts.** Fourteen `unavailable` windows in seven days on
`estado_de_la_impresion`: mostly 8–13 s, but also 207 s, 256 s, 372 s, 471 s and one of
**4440 s** on 08-08. Any of them can land on a start.

**`offline` is still not one of these.** It remains a fact about the connection: on 08-10 the
machine went `running → offline → running` ten times between 21:11 and 21:47 while printing
perfectly well. It is `unavailable` — the integration itself dropping — that costs edges.

## 2026-08-11 — `start_time` is the job identity upstream never documented

Reading a level tells you a print is running. It does not tell you *which* print, and
without that an inferred start cannot know whether the open row is this job or the last one.

`sensor.…_tiempo_de_inicio` answers it. Measured across both failures in one evening:

```
22:38:28  unavailable
22:38:40  2026-08-11T16:38:23+00:00
22:46:33  2026-08-11T16:38:23+00:00   (after the Home Assistant restart)
```

The value did not move — across a dropout *and* a restart — while the status sensor, both
name sensors and the bus events all reset. Distinct per job, too: the prints before it read
`2026-08-10T22:07:37Z`, `2026-08-10T17:55:05Z`, `2026-08-10T06:32:35Z`.

**It cannot be compared by equality.** Upstream publishes it truncated to the minute and
corrects it seconds later, sometimes by more than a minute:

```
01:04:34  2026-08-09T23:04:00+00:00
01:06:41  2026-08-09T23:06:37+00:00   ← same print
```

So the comparison is a tolerance, and five minutes is both far wider than any correction
observed and far narrower than the eight minutes between upstream's two announced starts for
one job on 08-08 — which must keep resolving to two rows, as they always have.

## 2026-08-11 — Two frozen `translation_key`s were transcribed, not captured

Read from `/config/.storage/core.entity_registry` on the reference instance. The serial
appears **uppercase** in every `unique_id` (`03900D640729564_stage`) and lowercase in the
entity id, which is why a first pass matching on the entity id's spelling found nothing.

| Sensor (localised entity id) | Frozen in code | Actually |
| --- | --- | --- |
| `sensor.…_nombre_del_gcode` | `gcode_name` | **`gcode_file`** |
| `sensor.…_modo_de_conexion_mqtt` | `connection_mode` | **`mqtt_mode`** |
| `binary_sensor.…_en_linea` | `online` | `online` ✓ |
| `sensor.…_bandeja_activa` | `active_tray` | `active_tray` ✓ |

**`gcode_name` cost a shipped fix.** v2.5 added it as `_job_name`'s fallback for the restart
gap and froze a fixture row to match, so the tests agreed with themselves while production
resolved nothing — every restart mid-print still wrote `unknown print`, which is what job
`3e752c9c` in the reference ledger is called. The fixture had been written from the entity
id rather than read from the registry. This is precisely the trap `docs/13 — Traps` names,
sprung inside the module whose own comments warn about it.

`connection_mode` never existed at all, and was still unfrozen — the caution paid off there.

**Two keys worth having, found in the same read.** `stage` carries a 70-option enum
(`printing`, `idle`, `offline`, and the whole `paused_*` family) and is the more specific
answer to *is this machine printing*; `print_status` speaks `gcode_state`'s coarser words.
They go unavailable at different moments, so both are watched and either is enough.
`subtask_name` gives the job name without the `NNNNNN-` prefix, and parks on the literal
`unknown` between prints — which a reader must refuse rather than pass through.

## 2026-08-15 — `start_time` is stale for the first minute of every print

The identity the entry above trusts is **wrong at exactly the moment the inferred start
reads it**. At the instant the stage sensor turns to `printing`, `start_time` has not been
republished yet and still names the print *before*. It corrects itself within a minute — but
the first row of every job was already opened carrying the stale figure.

Read off the reference ledger, six consecutive prints. Each row's stored
`printer_started_at` is the previous print's, exactly:

| Row opened (ledger) | `printer_started_at` stored | Belongs to |
| --- | --- | --- |
| 08-14 21:14:58 | 08-14 15:51:13 | the print before |
| 08-14 21:46:35 | 08-14 21:15:02 | the print before |
| 08-14 22:43:48 | 08-14 21:46:44 | the print before |
| 08-15 01:39:42 | 08-14 22:43:58 | the print before |
| 08-15 09:22:41 | 08-15 01:40:06 | the print before |
| 08-15 17:26:04 | 08-15 14:43:00 | the print before |

The announced start follows 16–56 s later with the corrected value. `_same_print` compared
the two, found *hours* of disagreement, and answered "a different print" — so every print
opened a second row, and v2.6's orphan detection sent the first one to the review queue
carrying the very grams the surviving row went on to deduct automatically.

**The two populations do not overlap.** Age of the open row at the moment the queue was
told, across all twelve `UNCLASSIFIED` reviews this instance has ever opened:

```
16.4  22.5  25.6  32.6  43.6  49.6  52.3  55.9   seconds   ← corrections, all false
17475  (4 h 51 m)                                          ← the one genuine loss
```

Two orders of magnitude, so the row's own age is the discriminator and five minutes sits
between them with 5x and 58x of margin. Widening `JOB_IDENTITY_TOLERANCE` would have had to
reach past four hours and would have blinded the detection that found the real one.

**One review in twelve was true.** Three of the false ones were repeats: a phantom row stays
`RUNNING`, so it keeps answering `_running_job`, and every later print re-detects it and
queues it again — the unique index only blocks a second *pending* card, so resolving one
brings it back on the next print.

**The correction is adopted, not only tolerated.** A row left holding the stale value reports
`printer_ended_at - printer_started_at` as the machine's elapsed time, and a five-hour print
would read as ten. Only a *later* reading is taken: a stale value names an earlier print and
upstream's truncation rounds down, so corrections only ever move forward.

## 2026-09-03 — A print was named after the file before it

Read off the recorder at the start event of a print at 15:17:33Z, with `ha-bambulab`'s
debug log beside it:

| Sensor | At `event_print_started` | Rewritten |
| --- | --- | --- |
| `subtask_name` | `Professional lab_Smart print AMS lite spool adapter PLA_PETG` | about 2 s *before* the event, by the cloud task fetch |
| `gcode_file` | `Professional lab_Smart print AMS lite spool adapter PLA_PETG.3mf` | with the task; reads `unknown` between prints |
| `gcode_file_downloaded` | `696790-P1 -TIE avenger.gcode` — the *previous* print | 15:17:51Z, after the FTP thread parsed the new 3MF |

pybambu fires `event_print_started` synchronously while it processes the MQTT message,
before any entity is refreshed, so at the bus event every sensor still holds the previous
message's values; `subtask_name` is current only because it was written two seconds
earlier. `_job_name` preferred the downloaded file, so every job was stored under the name
of the print before it. `subtask_name` sometimes arrives in the `Project/Name` slash form.

The numeric prefix on the downloaded-file sensor (`696790-`) is the cached 3MF's byte
size, not a cloud task id as `display_job_name`'s docstring claimed; the stripping is
unchanged.

## 2026-09-03 — An identical re-print republishes nothing

The per-tray plan was lost for a re-print whose figures equalled the previous print's.
Upstream parsed the file and computed the plan — its debug log read `AMS Tray 2: 7.22m |
21.88g` at 18:42:08Z — but the `print_weight` sensor's state *and* attributes were
unchanged, and Home Assistant emits no `state_changed` for an identical write. The recorder
holds no `print_weight` row between 15:17:41Z and 19:19:30Z. So the state-change tracker
never ran, the start had already discarded the held reading, `_plan_at_ending` found
nothing held for a machine it had watched start, and UC-04 opened a review with no figures
(review `497c3c96`). That review carried no lines at all, so the panel rendered the no-data
card with no tray rows: the user could neither type the grams nor pick a spool.

The signal that does fire is upstream's `printable_objects` sensor (`unique_id`
`<serial>_printable_objects`, state the object count, attribute `objects`). It is cleared
to `0` at print start — upstream logs *Clearing pick data* — and set to the count right
after the FTP parse, in the same coordinator refresh that writes the per-tray weights, and
it changes for an identical re-print too: `0` at 18:41:49Z, `1` at 18:42:08Z. The
cover-image entity changes at the parse as well, but three times per print, one of them a
cloud cover download that precedes the parse, so it is not used. `gcode_file_downloaded`
does not change on an identical re-print either.

## 2026-09-06 — Every print from the external spool ended in an empty review

Eight prints fed from the A1's external spool holder over one evening, and all eight opened a
review card asking what the print had used. The printer had said: the log carried, at
11:41:04Z, *printer <SERIAL> reports '49.59' g on the external spool; this ledger tracks AMS
consumption only, so the figure is not recorded*. The `print_weight` sensor publishes that
figure under the attribute key `External Spool`, beside the `AMS 1 Tray n` keys, in the same
burst and the same shape; the gateway parsed it and threw it away by design, because usage
was keyed by `TrayRef` and the holder has no tray. Each job row then closed with
`reported_usage = []`, UC-04 found nothing consuming, and opened an `UNMAPPED_USAGE` review —
on the released 2.7.4, with no lines at all (`estimated_usage = []`), so the card could not
even be filled in.

Two things were missing, not one. The ledger could *locate* a spool on the direct feed
(`ExternalSpool`, v2.0) but never *charge* it, and the panel offered no way to mount one there
in the first place — the live database held spools in trays 1, 3 and 4 and none on the
holder. v2.8 keys usage by `Feed` (a tray or `ExternalFeed`), carries the figure into the plan
like a tray's, deducts it from whichever spool is mounted on the holder, lists the holder
among a figureless review's placeholders, and gives the AMS view a fifth position to mount
into.

## 2026-09-07 — The holder's figure is written twice, and the second time as text

Three prints fed from the external spool closed with `reported_usage = []` on 2.8.0 (started
17:21Z, 22:15Z and 23:29Z on 2026-09-06), each opening an `UNMAPPED_USAGE` review listing the
loaded AMS trays at 0 g and no line for the holder. The recorder shows the `print_weight`
sensor written twice at every start: `"External Spool": 49.59` — a number — when the cloud
task data lands, and `"External Spool": "49.59"` — a string — one to forty-five seconds
later, right after the FTP thread parses `slice_info.config`, in the same refresh that raises
`printable_objects` to `1`. Nothing further is written for the rest of the print, so the string
is the sensor's last word on it.

`_weight` admitted only `int` and `float`, and `_tray_plan` marked a key recognised before
parsing its value. The string therefore translated to an observation with an *empty* plan — the
shape reserved for "the printer names no position" — which `_observe` held in place of the
real reading and `_plan_at_ending` handed to the ending; `_ended` took `{}` for figures and
wrote it over the 49.59 g the row already carried from the numeric write. AMS trays never hit
this: upstream's second write carries no tray key at all, which was already silence. The one
external print that kept its figure (15:42Z) did so by accident — its ending was reconciled
three seconds after a restart's numeric write and before the string one, through the
live-read branch.

Repaired three ways, each sufficient on its own: a decimal string is a figure; a recognised key
with no usable figure is silence, not an empty plan; and an ending with an empty plan falls
back to the row's figures exactly as an ending with none does. The live database still held no
spool on the holder, so every external print will keep opening a review — now with the
holder's line and figure on it — until one is mounted there.

---

## 2026-09-23 — What a second machine actually reports

The household gained an X2D (`20P5BJ661800330`) beside the A1 (`03900D640729564`), and this
release was designed against what both of them were read to say rather than against what one
of them had been assumed to. `ha-bambulab` 2.2.25, read from `/config/custom_components/bambu_lab/`
and `/config/.storage/core.device_registry` on the live host.

**`External Spool 2` is a key, and it is the whole reason a holder needs a number.**
`pybambu/models.py::get_print_weights` writes `values["External Spool"]`,
`values["External Spool 2"]` or `values[f"AMS {i//4+1} Tray {i%4+1}"]` for `i in range(16)`,
and the three are mutually exclusive — upstream branches between them
(`if ext[0].active … elif ext[1].active … else: the AMS loop`). The X2D's own weight sensor
carried `{"AMS 1 Tray 2": 113.66}` at the moment of capture; the A1's carried
`{"External Spool": 53.92}`.

**`active_tray`'s state is a filament name, and the position is in its attributes.**
`definitions.py:602-627`: `value_fn = ams.active_tray.name` — or the literal `"none"` — with
`ams_index` and `tray_index` as attributes, and `{}` for attributes when there is no active
tray at all. `pybambu/models.py:2637-2661` maps `ams_index == 255` to `external_spool[0]`,
`254` to `external_spool[1]`, `tray_index == 255` to nothing loaded, and anything else to
`data[ams_index].tray[tray_index]` — **both zero-based**. Observed: the X2D read state `"?"`
with `{ams_index: 254, tray_index: 3}`; the A1, printing from its holder, read
`{ams_index: 255, tray_index: 0}`.

This ledger had been parsing that sensor's *state* as an integer since the key was frozen,
so the Printer tab's **Active tray** field had shown a dash for every user, always. Not a
missing sensor — a misread one, and the kind of defect that hides behind a null policy
written to be honest about absence.

`active_ams_index` is per *nozzle* (`_nozzle_ams_index[active_nozzle]`), so one sensor answers
for whichever nozzle is currently selected. It identifies a position and says nothing about
which extruder is drawing through it, which is exactly the shape a ledger that charges
positions wants.

**The device registry names what the entity registry cannot.** `coordinator.get_ams_device`
writes `name = f"{device_type}_{serial}_AMS_{index+1}"` — `index` itself for an AMS HT, i.e.
128 and up — with `identifiers={(DOMAIN, ams_serial)}` and `via_device=(DOMAIN, printer_serial)`.
`coordinator.get_virtual_tray_device` writes `identifiers={(DOMAIN, f"{serial}_ExternalSpool{suffix}")}`
with suffix `""` or `"2"`, and `via_device=(DOMAIN, serial)`. The live
`core.device_registry` confirms `via_device_id` on both machines' AMS devices and on both of
the X2D's holders. That is an ordinal and an attribution stated outright, where the tray
`unique_id` carries only the AMS unit's own serial — see
[ADR-0009](adr/0009-the-device-registry-is-discovery-evidence.md).

**The holder sensor.** `translation_key="external_spool"`, `unique_id =
f"{device_type}_{serial}_ExternalSpool{suffix}_external_spool"` (`sensor.py:207`,
`definitions.py:708-738`), attributes `empty`, `tag_uid`, `tray_uuid`, `name`, `type`,
`color`, `tray_weight`, `active`, `state`. Live: the X2D's first holder read state `"?"` with
`{active: false, empty: true, state: 8, filament_id: "", type: "?", name: "?",
color: "#00000000", tray_weight: "0", remain: -1}`, and its second read `"Generic PETG"` with
`{active: false, empty: true, state: 8, filament_id: "GFG99", type: "PETG",
color: "#FFF144FF", nozzle_temp_min: "220", nozzle_temp_max: "270"}`. **An empty holder still
carries the previous occupant's name**, which is why the reader drops the name for a holder
reporting `empty: true` — the same rule `_read` applies to an emptied tray.

**`printer_name`'s `unique_id` is `<serial>_name`.** `definitions.py:565-570` reads
`key="name"`, and it carries an `exists_fn`, so the entity may not exist at all. A reader that
assumed the suffix was the translation key would strip `_printer_name`, match nothing, and
resolve no serial from a row that plainly carries one — silently, and only for the machines
whose other rows happened not to resolve one either.

**`mqtt_mode` reads `local` on the X2D, which is connected through the cloud.** That is
upstream's own claim about its own transport (`model.info.mqtt_mode`) and it travels verbatim.
Correcting it here would be this project inventing a fact it has no way to check; it is noted
so the next reader of the Printer tab knows the field is upstream's opinion rather than a
measurement ([14 §14.5](14-corrections-and-trash.md)).

## 2026-12-14 — An AMS with seven trays, and a name instead of a number

Read off a live **P3C** with its **AMS 3P** through `ha-bambulab`, mid-print, from tray 2.

**The AMS device is named `P3C_<serial>_AMS_3P`.** Model `AMS 3P`, `hw_version` `N11A04`,
`via_device` the printer, identifier `(bambu_lab, <ams serial>)` exactly like an AMS 2. What
is different is the tail: `3P` is a label, not an ordinal. `_AMS_(\d+)$` did not match it,
so the unit fell through to the *unnumbered* path and was followed as AMS 1 by default.

**It publishes seven tray sensors**, `…_tray_1` to `…_tray_7`, `translation_key: "tray"`,
each with a `slot` attribute from 1 to 7. `SlotIndex` refused 5, 6 and 7, so those three
trays were dropped during discovery.

**The weight sensor keys its figure `AMS 3P Tray 2`** (`137.8` g during that print), not
`AMS 1 Tray 2`. `AMS (\d+) Tray (\d+)` did not match it, so the figure was silently not a
position: a print from the AMS 3P was charged to no spool at all, tray 2 included.

**`active_tray` reads `{ams_index: 33, tray_index: 1}`** while printing from tray 2.
`tray_index` is zero-based as on every other machine. `ams_index` 33 is not one less than any
ordinal, and how upstream derives it is not documented anywhere this project could read. It
is therefore not decoded: the tray sensor's own `active: true` (and `in_extruder: true`)
stands on the tray that is feeding.

**Every tray, Bambu reels included, reported the all-zero `tag_uid` and `tray_uuid`** on this
reading. Whether that is the AMS 3P or this firmware (`02.00.32.04`) is not yet known. Reels on
this unit are therefore recognised by mounting, not by chip, until a reading says otherwise.
The odd/even chip parity described for the AMS 2 (2.6) has not been observed here at all.

What changed (v2.10): `SlotIndex` has no ceiling; a unit's tray count is the highest tray
sensor it published (`DiscoveredPrinter.ams_slots`) and the AMS view draws that many; a unit
that goes by a name is given the next ordinal after every one the printer numbers, so a lone
AMS 3P stays AMS 1 and no mounted reel moves; `AMS <name> Tray <n>` resolves through that name;
and a named unit's active tray is resolved by its tray index among that unit's trays.

**The H3C (nine trays) has not been read.** It is assumed to have the same shape with nine
sensors; the tests plant one so, under the label `3H`, which is a guess.
