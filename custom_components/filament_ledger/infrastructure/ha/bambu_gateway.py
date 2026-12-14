"""The AMS and the job lifecycle, read through `ha-bambulab` — the inbound printer boundary.

This is the only module in the project that touches another integration, and docs/05 §5.8
writes down exactly what it may touch: the entity registry, the state machine, state
change events, and `bambu_lab_event` on the bus. Nothing is imported from
`custom_components.bambu_lab` — its coordinator and config entry are internals with no
compatibility promise, and depending on them turns an upstream refactor into a corrupted
ledger.

Discovery never matches entity ids. The reference instance runs Spanish, so the tray
sensor is `sensor.…_ams_1_bandeja_1` (docs/12-field-notes.md); anything keyed on the
English string breaks for every user not running the developer's language. What *is*
stable is upstream's own identity: `platform == "bambu_lab"` plus the `translation_key` —
`tray` for the AMS trays, `external_spool` for the holders beside them, and the job
sensors' keys listed in `PRINT_SENSOR_KEYS`. Those translations live here and nowhere
else, per docs/05 §5.8 — and so does the per-tray-attribute translation: `AMS 1 Tray 1`
becomes the tray reference for tray 1 of AMS 1, `External Spool` becomes the machine's
first direct feed and `External Spool 2` its second (`ExternalFeed`), keyed beside the
trays since v2.8 — until then the holder's figure was dropped with a warning, and every
print fed from it ended figureless (docs/12-field-notes.md, 2026-09-06).

**A printer's serial comes off its job sensors' own `unique_id`s**, which upstream writes
as `<serial>_<translation_key>` — `00000000TESTSER_print_weight` in the frozen registry
fixture, anonymised but faithful in shape. That is the stable identity the domain's
`TrayRef` needs, read from evidence this repository already has rather than from a
`translation_key` nobody has confirmed. `_UNIQUE_ID_KEY` names the one sensor whose
suffix is not its translation key.

**A tray is attributed through the device registry, and only then by its `unique_id`**
(ADR-0009, docs/05 §5.8). The tray sensors hang off the AMS device, whose `via_device`
points at the printer's device and whose identifiers name the printer's serial exactly —
a first-party Home Assistant helper answering the question outright. The `unique_id`
route stays as the fallback: it reads
`A1_00000000TESTSER_AMS_00000000TESTAMS_tray_1`, the printer's serial is in there behind a
model prefix whose boundary is written down nowhere, and `_printer_of` asks whether a
serial the job sensors already resolved *appears in* it rather than parsing it. With one
printer every AMS is its, with none they take the reserved `UNIDENTIFIED` serial, and with
several an AMS naming no discovered machine is dropped rather than guessed at.

**Which AMS, and which holder, come from the same place.** The AMS device is named
`<model>_<serial>_AMS_<ordinal>` and the holder device is identified
`<serial>_ExternalSpool` or `<serial>_ExternalSpool2` — both read off the live instances on
2026-09-23. `device.name` rather than `name_by_user`, deliberately: Home Assistant writes a
user's rename to `name_by_user` and leaves `name` as the integration wrote it, so a renamed
AMS cannot move its ordinal.

Job events are filtered by device. The bus carries `bambu_lab_event` for every machine and
the payload names only a device id, so the gateway keeps a device-id-to-serial map built by
the same discovery — the trays hang off the AMS device, the job sensors off the printer — and
an event whose device is in neither is somebody else's. **The serial travels on the
translated event**, because the use case that receives it correlates an ending against the
running job *of that machine* and cannot recover from anywhere else which machine spoke.

Two conscious limitations, documented rather than discovered:

- **A machine has to be nameable to be followed.** With one printer an unreadable serial is
  answered by `UNIDENTIFIED_PRINTER`, which is exactly what such a ledger's rows carry. With
  several it is not answered at all: the sentinel means *the one machine this ledger has
  always followed*, and handing it to two live machines would merge two tray spaces into
  one. `_resolve_names` skips them, loudly, and the Printer tab counts them.
- **An AMS unit nobody can number is not placed beside ones that are numbered.** Where the
  registry numbers none of a machine's units the first by identity is followed as AMS 1 —
  v1's behaviour, kept — and the rest are named in a warning.

**Late binding, since v2.9.** A gateway built before `ha-bambulab` finished setting up used
to stay dormant until the entry was reloaded. It now watches the entity registry behind a
debouncer and re-runs discovery when it changes: the indexes are rebuilt, the state trackers
are re-armed over the new entity lists, and every `subscribe_discovery` listener is told so
the panel's subscription and the composition root can follow the machines that just
appeared. Held plans survive for the printers still followed — a reload mid-print must not
lose the figures already observed — and are pruned for the ones that went away.

`event_print_error` is deliberately not a lifecycle edge: upstream fires it mid-print
while the job keeps running, and the error code it announces is read off the error
sensor when the *ending* event arrives.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_track_state_change_event

from ...domain.error import InvalidValueError
from ...domain.port.printer_gateway import PrintListener, TrayListener
from ...domain.value.grams import Grams
from ...domain.value.identifiers import (
    FIRST_HOLDER,
    MAX_EXTERNAL_HOLDER,
    UNIDENTIFIED_PRINTER,
    AmsIndex,
    ExternalFeed,
    Feed,
    HolderIndex,
    PrinterSerial,
    SlotIndex,
    TrayRef,
)
from ...domain.value.percentage import Percentage
from ...domain.value.print_event import (
    UNKNOWN_JOB_NAME,
    PrintEnded,
    PrintEvent,
    PrintPlanObserved,
    PrintStarted,
)
from ...domain.value.print_job_state import PrintJobState
from ...domain.value.tray_reading import TrayReading
from .bambu_discovery import UPSTREAM_PLATFORM, PrinterDiscovery, device_entry, discover
from .bambu_readings import (
    WeightObservation,
    attribute_index,
    non_blank_text,
    read_tray,
    tray_plan,
)

if TYPE_CHECKING:
    from homeassistant.core import CALLBACK_TYPE

LOGGER = logging.getLogger(__name__)


# The stages that mean **a print is in progress on this machine**, off the `stage` sensor's
# own enum — 70-odd options, read verbatim from the reference instance's entity registry
# (docs/12-field-notes.md, 2026-08-11).
#
# `printing` is the unambiguous one. The `paused_*` family — `paused_user`,
# `paused_filament_runout`, `paused_nozzle_clog` and the rest — is admitted by prefix
# because a paused print is a print: it has a row's worth of job in front of it, and a
# machine cannot pause what it is not running.
#
# **Everything else is refused, including the stages that plainly happen during a print.**
# `heating_hotend`, `filament_loading`, `calibrating_extrusion` and their neighbours occur
# inside a job *and* during a calibration a machine runs while idle, and there is no third
# signal here to tell those apart. Admitting them would let an idle calibration mint a
# phantom job — the exact failure `PrintStarted.derived` is bounded to prevent — while
# refusing them costs nothing at all: the stage reaches `printing` moments later, and the
# inference is a level that is read again on every transition rather than an edge that is
# missed once and gone.
_PRINTING_STAGE = "printing"
_PAUSED_STAGE_PREFIX = "paused_"

# The same question asked of `print_status`, whose vocabulary is upstream's `gcode_state`.
# Both sensors are consulted and **either one is enough**, because they fail separately: a
# reconnect leaves them unavailable at different moments, and the reading that survives is
# the one that answers. Neither can say `printing` about an idle machine, so the union
# widens availability without widening what is claimed.
_RUNNING_STATUSES = frozenset({"running", "pause"})

# Minutes per unit the `remaining_time` sensor may declare — every duration unit Home
# Assistant defines (`UnitOfTime`: d, h, min, s, ms, µs), with the long spellings, the
# `hr` abbreviation, the plain-ASCII `us`, and both micro glyphs (U+00B5 and U+03BC)
# riding along. The empty string is a sensor declaring nothing, read as minutes because
# minutes were this reader's original assumption. A unit absent from this table converts
# nothing: `_remaining_minutes` drops the reading rather than guess.
_MINUTES_PER_DECLARED_UNIT = {
    "d": 1440.0,
    "days": 1440.0,
    "h": 60.0,
    "hr": 60.0,
    "hours": 60.0,
    "min": 1.0,
    "minutes": 1.0,
    "": 1.0,
    "s": 1 / 60,
    "seconds": 1 / 60,
    "ms": 1 / 60_000,
    "milliseconds": 1 / 60_000,
    "µs": 1 / 60_000_000,
    "μs": 1 / 60_000_000,
    "us": 1 / 60_000_000,
    "microseconds": 1 / 60_000_000,
}

# A countdown a year long is not a countdown. Nothing a printer runs takes that long, so
# a figure past this line is upstream noise — refused in the same spirit as `Grams.of`
# refusing a figure too large to quantise.
_MINUTES_IN_A_YEAR = 525_600


# How long a burst of registry changes is allowed to coalesce before discovery re-runs.
# Setting up `ha-bambulab` registers dozens of entities within a second or two, and each
# one is an `entity_registry_updated`; a rescan per row would rebuild every index dozens of
# times and tell the panel about each. Long enough to cover that burst, short enough that a
# user who has just added a printer does not notice the wait.
_REDISCOVERY_COOLDOWN_S = 5.0

BAMBU_LAB_EVENT = "bambu_lab_event"
EVENT_PRINT_STARTED = "event_print_started"
EVENT_PRINT_FINISHED = "event_print_finished"
EVENT_PRINT_CANCELED = "event_print_canceled"
EVENT_PRINT_FAILED = "event_print_failed"

_OUTCOMES = {
    EVENT_PRINT_FINISHED: PrintJobState.FINISHED,
    EVENT_PRINT_CANCELED: PrintJobState.CANCELLED,
    EVENT_PRINT_FAILED: PrintJobState.FAILED,
}

# The same two endings, read off the status sensor instead of announced on the bus — the
# ledger's second, independent path to *this print stopped* (docs/05 §5.8).
#
# **It exists because the bus event is not delivered when it is needed most.** Upstream
# fires `event_print_finished` only on a transition it observed, and guards it with
# `previous_gcode_state != "unknown"` (`pybambu/models.py`) — a reconnection resets that to
# `unknown`, so a machine whose connection drops across its own ending announces nothing at
# all. Measured on the reference instance (docs/12-field-notes.md, 2026-08-08): a
# seven-hour print reached `finish` at 21:12:29 UTC after the sensor went unavailable at
# 21:08:13, and no terminal event was ever fired for it — 248.41 g the ledger never heard
# about, against 26 endings out of 26 that had been announced correctly before it.
#
# `offline` is deliberately absent, and so is `pause`. Both are states of the *connection*
# or of the machine, not of the job: the same print flickered offline and back dozens of
# times while it was running perfectly well.
#
# **Cancelled cannot be told from failed here, and is not guessed at.** Upstream
# distinguishes them by a `print_error` code on the MQTT payload, which the sensor does not
# carry; its `gcode_state` calls both `failed`. Both open a review either way, so the cost
# is a word on a card a human is already reading — and inventing the distinction would put
# a confident wrong label on the one path that exists for when nothing else spoke.
_DERIVED_OUTCOMES = {
    "finish": PrintJobState.FINISHED,
    "failed": PrintJobState.FAILED,
}


# What the `active_tray` sensor's `ams_index` attribute means when it is not an AMS unit's
# zero-based ordinal: upstream's `active_tray` property indexes `external_spool[255 - i]`,
# so 255 is the first holder and 254 the second (`pybambu/models.py`, read 2026-09-23).
_HOLDER_BY_ACTIVE_INDEX = {
    255: FIRST_HOLDER,
    254: HolderIndex(MAX_EXTERNAL_HOLDER),
}

# What `tray_index` reads when the position holds nothing at all — the same 255 that means
# *the first holder* one attribute over, which is why the two are read together and never
# separately.
_NOTHING_LOADED = 255

# What a job is called when the name sensors cannot say is `UNKNOWN_JOB_NAME`, imported
# above. It lived here until 2026-09-03 and moved to the print events because the receiving
# use case has to recognise it too: a row opened under it is corrected by the first named
# observation, and nothing is ever renamed *to* it.

# The three sensors docs/14 §14.5 names for the Printer tab — active tray, online,
# connection mode — waited here through v1.4 and v2.5 for their keys to be read rather than
# guessed. They were read on 2026-08-11, off the reference instance's `core.entity_registry`
# (docs/12-field-notes.md), and they are in `bambu_discovery.PRINT_SENSOR_KEYS`.
#
# **Two of the three guesses were right and the third was not**, which is the whole argument
# for having waited. `active_tray` and `online` are upstream's keys verbatim — `online` on a
# `binary_sensor` rather than a `sensor`, which discovery does not care about because it
# matches on platform and key. `connection_mode` does not exist anywhere in upstream: the
# reference instance's `sensor.…_modo_de_conexion_mqtt` reads `translation_key: "mqtt_mode"`.
# A constant frozen on the plausible-sounding guess would have discovered nothing and
# reported "the printer did not say" forever, for every user, with no error anywhere to
# suggest the key was ours rather than theirs.
#
# `MQTT_MODE_KEY` names the survivor of that correction so the reader below and the
# serialiser agree on one spelling.
MQTT_MODE_KEY = "mqtt_mode"


@dataclass(frozen=True, slots=True)
class PrinterError:
    """The error sensor as it reads right now.

    `active` is the binary state; `code` is the verbatim integer off its attributes, or
    `None` when the sensor exposes none. The two are separate facts: upstream can report
    an error without a code, and inventing one from the flag would put a searchable HMS
    quad on the screen that matches nothing.
    """

    active: bool
    code: int | None


@dataclass(frozen=True, slots=True)
class JobStatus:
    """The job sensors at the moment they are asked — the read-only glance of docs/14 §14.5.

    Every field but `name` is nullable, and null means *the sensor did not say*. That is
    the gateway's standing policy applied to display: a missing figure is not a figure of
    zero, and the tab renders a dash for each one. `name` alone has a stated fallback
    (`UNKNOWN_JOB_NAME`), because a blank job name reads as a rendering bug.

    `remaining_minutes` is the one field whose absence covers two situations, and they
    render identically on purpose: the sensor said nothing, and there is no job for it to
    say anything about. See `_remaining_minutes`.
    """

    status: str | None
    name: str
    current_layer: int | None
    total_layers: int | None
    progress: Percentage | None
    error: PrinterError | None
    remaining_minutes: int | None


class BambuLabGateway:
    """`PrinterGateway`, implemented against `ha-bambulab`'s public entity surface.

    Discovery runs at construction — registry reads are synchronous and the composition
    root constructs the gateway inside `async_setup_entry` — and again whenever the entity
    registry changes, behind a debouncer, so a machine that appears after this entry loaded
    is followed without a reload.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._listeners: list[TrayListener] = []
        self._job_listeners: list[PrintListener] = []
        self._discovery_listeners: list[Callable[[], None]] = []
        self._unsubscribe: CALLBACK_TYPE | None = None
        self._unsubscribe_jobs: CALLBACK_TYPE | None = None
        self._unsubscribe_weights: CALLBACK_TYPE | None = None
        self._unsubscribe_status: CALLBACK_TYPE | None = None
        self._unsubscribe_objects: CALLBACK_TYPE | None = None
        # The last weight-sensor reading each machine *published with tray keys in it*,
        # held here because a single instant is not enough to read it — see
        # `_on_weight_state_change` for the measurements that forced this. Keyed by
        # serial, so two machines printing at once can never read each other's figures,
        # and emptied both by `detach` and by each machine's own print starting.
        self._observations: dict[PrinterSerial, WeightObservation] = {}
        # Which machines this gateway watched *start* the job they are now running. It is
        # the difference between "nothing was published during this job" and "this
        # gateway was not alive when the job began", and `_plan_at_ending` says why those
        # two absences must be answered differently.
        self._started: set[PrinterSerial] = set()
        self._discovery = discover(hass)
        self._index(self._discovery)
        # Late binding (v2.9). The registry event fires once per entity, and setting up
        # `ha-bambulab` registers dozens within a second, so the rescan is debounced rather
        # than run per row — `_REDISCOVERY_COOLDOWN_S` carries the measurement.
        self._rediscovery: Debouncer[None] = Debouncer(
            hass,
            LOGGER,
            cooldown=_REDISCOVERY_COOLDOWN_S,
            immediate=False,
            function=self._rediscover,
        )
        self._unsubscribe_registry: CALLBACK_TYPE | None = hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, self._on_registry_change
        )

    def _index(self, discovery: PrinterDiscovery) -> None:
        """Rebuild every index the hot paths read, from one discovery.

        Called at construction and again on every re-discovery, which is the whole reason
        it is a method: a second copy of this wiring would be a second place for a new
        index to be forgotten, and the symptom would be a tracker watching entities that
        no longer exist.
        """
        self._printers = {printer.serial: printer for printer in discovery.printers}
        self._unnamed_printers = discovery.unnamed
        # The two indexes every hot path reads: a bus event names a device, and a state
        # change names an entity. Both are built once here rather than searched per event.
        self._printer_by_device = {
            printer.device_id: printer.serial
            for printer in discovery.printers
            if printer.device_id is not None
        }
        self._entity_by_tray = {
            tray: entity_id
            for printer in discovery.printers
            for tray, entity_id in printer.trays.items()
        }
        self._tray_by_entity = {entity_id: tray for tray, entity_id in self._entity_by_tray.items()}
        # The third index: a weight-sensor change names an entity, and the plan it carries
        # belongs to exactly one machine.
        self._printer_by_weight = {
            entity_id: printer.serial
            for printer in discovery.printers
            if (entity_id := printer.sensors.get("print_weight")) is not None
        }
        # The fourth: a lifecycle *level* changed, and the edge it may describe — an ending
        # or a start — belongs to exactly one machine. Same shape as the weights above, and
        # resolved from the same discovery.
        #
        # **Both level sensors are indexed, and either one firing is enough.** They report
        # the same fact in two vocabularies and they fail separately: a reconnect leaves
        # them unavailable at different moments, and whichever recovers first is the one
        # that gets the ledger looking. `_on_status_state_change` answers each question from
        # the level rather than from the payload, so which of the two woke it never matters.
        self._printer_by_status = {
            entity_id: printer.serial
            for printer in discovery.printers
            for key in ("print_status", "stage")
            if (entity_id := printer.sensors.get(key)) is not None
        }
        # The fifth: the object-count sensor, whose *edge* rather than its value says that
        # this job's 3MF has been parsed and the weight sensor beside it rewritten. Same
        # shape as the weights above, and `_on_objects_state_change` says why it exists.
        self._printer_by_objects = {
            entity_id: printer.serial
            for printer in discovery.printers
            if (entity_id := printer.sensors.get("printable_objects")) is not None
        }

    @callback
    def _on_registry_change(self, _event: Event[Any]) -> None:
        """Runs inside Home Assistant's event loop, so it must never raise.

        Every registry change is a candidate, including the hundreds this integration's own
        entities cause and the ones another integration causes: filtering here on what the
        event *says* would mean trusting a payload shape upstream never promised, where
        comparing the resulting discovery costs one registry read per burst and cannot be
        wrong. `_rediscover` does nothing at all when nothing it reads has changed.
        """
        self._hass.async_create_task(self._rediscovery.async_call())

    @callback
    def _rediscover(self) -> None:
        """Re-read the registry and adopt the result, when it differs from what is held.

        **The comparison is the whole guard.** `PrinterDiscovery` is frozen and compares by
        value, so the ordinary case — an unrelated entity being renamed, or this
        integration's own sensors being written — reaches `==` and stops there, telling
        nobody. Only a difference costs anything.

        Re-arming rather than rebuilding: a change that adds a machine must leave the
        trackers watching the union, and `async_track_state_change_event` takes its entity
        list at registration, so the old tracker is cancelled and a new one installed over
        the new list. The subscriptions themselves — who is listening — are untouched.

        **Held plans survive for the printers still followed.** `_observations` is what a
        job's figures are charged from at its ending, and a discovery that happened to run
        mid-print must not throw them away; the machines that went away are pruned, because
        a plan for a printer nobody follows is a plan nobody can spend.
        """
        discovery = discover(self._hass)
        if discovery == self._discovery:
            return
        self._discovery = discovery
        followed = {printer.serial for printer in discovery.printers}
        self._observations = {
            printer: observation
            for printer, observation in self._observations.items()
            if printer in followed
        }
        self._started &= followed
        self._index(discovery)
        self._rearm()
        LOGGER.debug(
            "discovery changed: now following %s", sorted(serial.value for serial in followed)
        )
        for listener in list(self._discovery_listeners):
            listener()

    def _rearm(self) -> None:
        """Point every installed tracker at the entity list discovery just produced."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self._unsubscribe_weights is not None:
            self._unsubscribe_weights()
            self._unsubscribe_weights = None
        if self._unsubscribe_status is not None:
            self._unsubscribe_status()
            self._unsubscribe_status = None
        if self._unsubscribe_objects is not None:
            self._unsubscribe_objects()
            self._unsubscribe_objects = None
        self._arm_trays()
        self._arm_jobs()

    def _arm_trays(self) -> None:
        """Watch the tray sensors, if anybody asked and there are any to watch."""
        if not self._listeners or not self._tray_by_entity or self._unsubscribe is not None:
            return
        self._unsubscribe = async_track_state_change_event(
            self._hass, list(self._tray_by_entity), self._on_tray_state_change
        )

    def _arm_jobs(self) -> None:
        """Watch everything a job listener needs: the bus, the weights, the levels, the
        parse edge. Each is installed once and shared by every listener, and each is a
        no-op while discovery has found nothing for it to watch."""
        if not self._job_listeners:
            return
        if self._unsubscribe_jobs is None and self._printer_by_device:
            self._unsubscribe_jobs = self._hass.bus.async_listen(
                BAMBU_LAB_EVENT, self._on_job_event
            )
        # The weight sensors are followed for the same reason the trays are: what they say
        # has to be *observed over the job*, not sampled when it ends. Installed with the
        # bus listener because the held plan has exactly one consumer — the job events —
        # and a gateway nobody asked for job events from has nothing to hold.
        #
        # This only ever sees changes from here on, which is precisely why
        # `_plan_at_ending` keeps a live read for the job that was already running when
        # this subscription was made.
        if self._unsubscribe_weights is None and self._printer_by_weight:
            self._unsubscribe_weights = async_track_state_change_event(
                self._hass, list(self._printer_by_weight), self._on_weight_state_change
            )
        # The status sensors, for the same consumer and the reason `_DERIVED_OUTCOMES`
        # gives: this is the path that speaks when the bus does not.
        if self._unsubscribe_status is None and self._printer_by_status:
            self._unsubscribe_status = async_track_state_change_event(
                self._hass, list(self._printer_by_status), self._on_status_state_change
            )
        # The object-count sensors, for the same consumer: their rising edge is the one
        # signal that fires for a re-print whose figures equal its predecessor's — the
        # weight sensor is rewritten with the same state and attributes, and Home
        # Assistant announces nothing for an identical write. `_on_objects_state_change`
        # carries the measurement. A machine whose upstream predates the sensor simply has
        # no entity here and is followed by its weight changes alone, as before.
        if self._unsubscribe_objects is None and self._printer_by_objects:
            self._unsubscribe_objects = async_track_state_change_event(
                self._hass, list(self._printer_by_objects), self._on_objects_state_change
            )

    def subscribe_discovery(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Be told when the set of followed machines changes. Returns the unsubscribe.

        The listener takes no argument and is expected to ask the gateway again: what
        changed is *everything discovery answers*, and a payload naming one difference
        would invite a reader to apply it incrementally to state it does not own.
        """
        self._discovery_listeners.append(listener)

        @callback
        def remove() -> None:
            if listener in self._discovery_listeners:
                self._discovery_listeners.remove(listener)

        return remove

    @property
    def dormant(self) -> bool:
        """Whether discovery found no trays — `ha-bambulab` absent or not yet set up.

        The on-demand sync reads this to answer honestly: a dormant gateway has no trays
        to report, which is a different fact from four empty ones. Reloading the entry
        after the upstream integration appears re-runs discovery, per the module policy.
        """
        return not self._entity_by_tray

    @property
    def printers(self) -> tuple[PrinterSerial, ...]:
        """Every machine this ledger follows, in one canonical order.

        Ordered by serial rather than by the order the registry happened to yield, so the
        AMS view's sections and the Printer tab's do not reshuffle between restarts. A
        household with one machine gets a one-element tuple; a ledger with no discoverable
        printer gets an empty one, which is *no machine was identified* rather than *one
        machine called UNIDENTIFIED* — a distinction the Printer tab renders differently.
        """
        return tuple(sorted(self._printers))

    @property
    def default_printer(self) -> PrinterSerial | None:
        """The machine a caller that named no printer means — or `None` when nobody can say.

        Exactly one followed machine is the only case with an unambiguous answer, and it is
        the case every automation written against v1 was written in: naming a serial for the
        only machine in the house would be ceremony rather than precision. With several,
        there is no such thing as *the* printer and the absence is refused rather than
        resolved (`LedgerRuntime.tray_printer`, docs/05 §5.4).

        With none followed the answer is `UNIDENTIFIED_PRINTER` — the name migration 0007
        wrote into the rows it could not name — so a printerless ledger keeps one consistent
        tray space instead of two that never meet.
        """
        if not self._printers:
            return UNIDENTIFIED_PRINTER
        if len(self._printers) > 1:
            return None
        return next(iter(self._printers))

    @property
    def unnamed_printers(self) -> int:
        """How many machines were found and passed over for having no readable serial.

        Zero on every instance whose upstream writes `unique_id`s the documented way, which
        is every instance this repository has evidence of. It is reported rather than only
        logged for the reason the ignored serials were in v1.4: a machine the ledger is not
        following is exactly the fact a log will not tell anybody.
        """
        return self._unnamed_printers

    @property
    def discovered(self) -> bool:
        """Whether discovery found anything at all — trays *or* job sensors.

        `dormant` above asks the narrower tray question, because the reconciliation pass
        has nothing to do without trays. The Printer tab asks the wider one: a machine
        whose job sensors resolved still has a status worth showing even if its AMS did
        not, and answering `dormant` there would hide a printer that is plainly present
        (docs/14 §14.5).
        """
        return bool(self._entity_by_tray) or bool(self._printer_by_device)

    @property
    def watched_entity_ids(self) -> frozenset[str]:
        """Every entity whose change can alter what the Printer tab shows.

        Discovery already resolved these — every machine's tray sensors and job sensors —
        and the reconciliation pass already subscribes to the tray half. Exposing the union
        lets the panel's subscription push a new snapshot when one of *these* changes, rather
        than the panel asking again on a timer or on every unrelated thing that happens in
        the house.

        The set is what discovery found. A dormant gateway returns an empty one, and a
        subscription over nothing correctly never fires.

        `remaining_time` joining the set is what makes a countdown count down: the sensor
        changes about once a minute during a print, and each change pushes one debounced
        snapshot. That is still nothing polling — it is the machine saying so — and a
        remaining time frozen at whatever it read when the tab was opened would be the
        stalest possible figure on a page whose whole point is being current (docs/14
        §14.5, amended v1.1).

        The holder sensors join it for the plainest reason of all: since v2.9 the AMS view
        renders a card per holder off what they say, so a reel going on or off one has to
        reach the panel the same way a tray's does.
        """
        return (
            frozenset(self._entity_by_tray.values())
            | frozenset(
                entity_id
                for printer in self._printers.values()
                for entity_id in printer.sensors.values()
            )
            | frozenset(
                entity_id
                for printer in self._printers.values()
                for entity_id in printer.holders.values()
            )
        )

    def current_job_status(self, printer: PrinterSerial) -> JobStatus:
        """What one machine says about its job right now.

        Read through the very same total, never-raising readers the lifecycle events use
        (`_text_state`, `_layer`, `_progress`, `_error_code`), so an unavailable sensor is
        `None` here exactly as it is there. **Reading writes nothing** — the Printer tab is
        a glance, and the sync button on Inventory remains the one mutation path.

        A serial this gateway does not follow reads as a machine that reported nothing,
        rather than raising: every reader below resolves through `_sensor_state`, which
        answers `None` for a sensor it cannot find, and there is no shape of *unknown
        printer* that is more honest than *said nothing*.
        """
        return JobStatus(
            status=self._text_state(printer, "print_status"),
            name=self._job_name(printer),
            current_layer=self._layer(printer, "current_layer"),
            total_layers=self._total_layers(printer),
            progress=self._progress(printer),
            error=self._printer_error(printer),
            remaining_minutes=self._remaining_minutes(printer),
        )

    def online(self, printer: PrinterSerial) -> bool | None:
        """Whether upstream considers this machine reachable — `None` when it did not say.

        A binary sensor, so the reading is `STATE_ON` against anything else; an absent or
        unavailable one is `None` rather than `False`, because *the sensor is not there* and
        *the printer is unreachable* are different facts and the tab renders them
        differently. Note the asymmetry with the print levels: a machine can be `online` and
        idle, so this answers nothing about whether a job is running (`_is_printing` does).
        """
        state = self._sensor_state(printer, "online")
        return None if state is None else state.state == STATE_ON

    def connection_mode(self, printer: PrinterSerial) -> str | None:
        """How upstream is talking to this machine — `mqtt_mode`, verbatim.

        The key `FUTURE_PRINT_SENSOR_KEYS` guessed as `connection_mode`, which exists
        nowhere; `MQTT_MODE_KEY` carries the correction and the reason it mattered. The
        value travels verbatim because its vocabulary is upstream's and this boundary has no
        business translating a word it has not captured the full set of.
        """
        return self._text_state(printer, MQTT_MODE_KEY)

    def active_feed(self, printer: PrinterSerial) -> Feed | None:
        """Which position is feeding right now, or `None` when the machine did not say.

        **The state is a filament name, and this reader never touches it.** Upstream's
        `active_tray` sensor answers `ams.active_tray.name` — `Generic PETG`, or `?` — while
        the position rides on its attributes as `ams_index` and `tray_index`. Until v2.9 the
        gateway parsed the state as an integer, so the Printer tab's active-tray field was a
        dash on every machine, always: not a missing sensor, a misread one
        (docs/12-field-notes.md, 2026-09-23).

        Both indexes are zero-based, and both are read together because 255 means two
        different things in the two attributes: `ams_index` 255 and 254 are the first and
        second direct feeds (`_HOLDER_BY_ACTIVE_INDEX`), while `tray_index` 255 means
        nothing is loaded at all. So a holder is answered only when something is on it, and
        an AMS ordinal is answered as the printer numbers it — one more than the index.

        **This says nothing about a nozzle.** Upstream reports the active tray of whichever
        nozzle is currently selected (`_nozzle_ams_index[active_nozzle]`), so it identifies
        a position and never which extruder is drawing through it. The ledger charges
        positions, which is exactly what this answers.

        Total, like every reader here: an absent or unavailable sensor, an attribute of the
        wrong shape, and an index no position could have all read as `None`.
        """
        state = self._sensor_state(printer, "active_tray")
        if state is None:
            return None
        ams = attribute_index(state, "ams_index")
        tray = attribute_index(state, "tray_index")
        if ams is None or tray is None or tray == _NOTHING_LOADED:
            return None
        holder = _HOLDER_BY_ACTIVE_INDEX.get(ams)
        if holder is not None:
            return ExternalFeed(printer, holder)
        discovered = self._printers.get(printer)
        if discovered is not None and discovered.ams_labels:
            named = set(discovered.ams_labels.values())
            numbered = {unit.value for unit in discovered.ams_units if unit not in named}
            if ams + 1 not in numbered:
                return self._active_named_tray(printer, ams, tray + 1)
        try:
            position = TrayRef(printer=printer, ams=AmsIndex(ams + 1), slot=SlotIndex(tray + 1))
        except InvalidValueError:
            position = None
        if position is None or not self._could_be_a_tray(position):
            LOGGER.debug(
                "active_tray on %s reads ams_index %s, tray_index %s, which names no "
                "position this ledger can hold",
                printer,
                ams,
                tray,
            )
            return None
        return position

    def _could_be_a_tray(self, tray: TrayRef) -> bool:
        """Whether a position could exist: inside its unit, when the unit was discovered.

        A unit discovery never met is taken at the printer's word, as it always has been —
        a second AMS whose sensors have not arrived is still a place a reel can feed from.
        A unit it did meet has the trays it published and no more, which is what stops
        `tray_index: 9` on a four-tray AMS from naming a tenth tray now that `SlotIndex`
        has no ceiling of its own.
        """
        discovered = self._printers.get(tray.printer)
        if discovered is None or tray.ams not in discovered.ams_slots:
            return True
        return tray.slot.value <= discovered.ams_slots[tray.ams]

    def _active_named_tray(self, printer: PrinterSerial, ams: int, slot: int) -> Feed | None:
        """The active tray on a machine with a unit that goes by a name, like the AMS 3P.

        Such a unit reports an `ams_index` of its own derivation — the P3C's AMS 3P read 33
        on 2026-12-14, with `tray_index: 1` while printing from tray 2 — which is not one
        less than any ordinal and is not documented anywhere this ledger could read. So it
        is not decoded. The tray's own sensor says `active: true` on exactly the tray that
        is feeding, and that is asked instead, among the named units' trays at the slot
        the printer gave: a guess would be a position invented, and this is a position
        the machine stated twice.
        """
        discovered = self._printers[printer]
        named = set(discovered.ams_labels.values())
        candidates = [
            (tray, entity_id)
            for tray, entity_id in discovered.trays.items()
            if tray.ams in named and tray.slot.value == slot
        ]
        if len(candidates) > 1:
            candidates = [
                (tray, entity_id)
                for tray, entity_id in candidates
                if (state := self._hass.states.get(entity_id)) is not None
                and state.attributes.get("active") is True
            ]
        if len(candidates) != 1:
            LOGGER.debug(
                "active_tray on %s reads ams_index %s, tray %s, which no single named unit "
                "answers to",
                printer,
                ams,
                slot,
            )
            return None
        return candidates[0][0]

    def _ams_labels(self, printer: PrinterSerial) -> dict[str, AmsIndex]:
        discovered = self._printers.get(printer)
        return discovered.ams_labels if discovered is not None else {}

    def printer_name(self, printer: PrinterSerial) -> str | None:
        """What this machine is called, for display — never for identity.

        The printer's own `printer_name` sensor first, because that is the name the machine
        answers to and the one a user reads in Bambu Studio. The device registry second,
        preferring `name_by_user`: a household that renamed the device in Home Assistant
        meant that name for every surface, and this is the one place where a rename *should*
        win — unlike the AMS ordinal, which is read from `name` precisely so a rename cannot
        move it.

        `None` when neither says, and the panel then shows the serial alone. The serial
        remains what every row, every tray reference and every mount is keyed by; a name is
        a label on top of it (docs/14 §14.5).
        """
        spoken = self._spoken_name(printer, "printer_name")
        if spoken is not None:
            return spoken
        discovered = self._printers.get(printer)
        device_id = discovered.device_id if discovered is not None else None
        if device_id is None:
            return None
        device = device_entry(self._hass, device_id)
        if device is None:
            return None
        return device.name_by_user or device.name

    def ams_units(self, printer: PrinterSerial) -> tuple[AmsIndex, ...]:
        """Every AMS ordinal discovery resolved for this machine, in the printer's order.

        Empty for a machine with no AMS at all — which is a real configuration, and a
        different fact from *one unit whose trays could not be read*.
        """
        discovered = self._printers.get(printer)
        return discovered.ams_units if discovered is not None else ()

    def ams_slots(self, printer: PrinterSerial) -> dict[AmsIndex, int]:
        """How many trays each discovered unit has — four, one, seven, nine.

        Empty when nothing was discovered, and the AMS view then floors a unit at four,
        which is what every unit was before the P3C.
        """
        discovered = self._printers.get(printer)
        return dict(discovered.ams_slots) if discovered is not None else {}

    def holders(self, printer: PrinterSerial) -> tuple[HolderIndex, ...]:
        """Every direct feed this machine has an entity for, in numbered order.

        Empty when upstream published no holder sensor for it. The panel floors the union
        at the first holder rather than rendering nothing, because every Bambu printer has
        at least one holder whether or not an entity describes it — but that flooring is
        the view's decision, and this reader states only what was actually discovered.
        """
        discovered = self._printers.get(printer)
        return tuple(sorted(discovered.holders)) if discovered is not None else ()

    def holder_empty(self, printer: PrinterSerial, holder: HolderIndex) -> bool | None:
        """Whether the printer reports a spool on that holder — `None` when it did not say.

        The same three-way answer a tray gives, and for the same reason: *no spool* and *no
        reading* are different facts, and a card that rendered them identically would tell a
        user their reel had been unmounted because a sensor blinked.
        """
        state = self._holder_state(printer, holder)
        if state is None:
            return None
        empty = state.attributes.get("empty")
        return empty if isinstance(empty, bool) else None

    def holder_name(self, printer: PrinterSerial, holder: HolderIndex) -> str | None:
        """The filament name the printer reports on that holder, or `None`.

        A hint, never an identity: the holder has no RFID reader on most machines, so this
        is whatever the user told the printer the spool was. It rides to the panel so a card
        for an occupied holder can say what is on it.

        **An empty holder describes no spool**, which is `read_tray`'s rule for an emptied tray
        applied one position over: whatever name the attributes still carry is a leftover of
        the previous occupant, not an observation. The live X2D's free holder reads `?` —
        upstream's placeholder — and putting that on a card would be rendering a
        placeholder as a filament.
        """
        state = self._holder_state(printer, holder)
        if state is None or state.attributes.get("empty") is not False:
            return None
        return non_blank_text(state.attributes.get("name"))

    def _holder_state(self, printer: PrinterSerial, holder: HolderIndex) -> State | None:
        discovered = self._printers.get(printer)
        entity_id = discovered.holders.get(holder) if discovered is not None else None
        if entity_id is None:
            return None
        state = self._hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        return state

    def subscribe(self, listener: TrayListener) -> None:
        """Register a listener for tray changes. Registration itself does no I/O.

        The state-change tracker is installed on the first subscription and shared by all
        of them. **The listener is kept even when nothing was discovered**, which is what
        late binding costs and buys: a gateway built before `ha-bambulab` finished setting
        up watches nothing yet, and `_rediscover` arms the tracker for this listener the
        moment trays appear, rather than leaving the subscription silently dead until the
        entry is reloaded.
        """
        if not self._entity_by_tray:
            LOGGER.debug(
                "no %s tray entities found yet; the gateway stays dormant until the "
                "registry says otherwise",
                UPSTREAM_PLATFORM,
            )
        self._listeners.append(listener)
        self._arm_trays()

    def subscribe_jobs(self, listener: PrintListener) -> None:
        """Register a listener for job lifecycle events. Registration itself does no I/O.

        The bus listener is installed on the first subscription and shared by every machine:
        one `bambu_lab_event` subscription carries the whole house, and the device id on each
        event is what says which printer spoke. Without a discovered printer device there is
        nothing to resolve those events against, so nothing is watched yet — and, as with
        the trays, the listener is kept so re-discovery can arm it later.
        """
        if not self._printer_by_device:
            LOGGER.debug(
                "no %s print sensors found yet; job events stay dormant until the "
                "registry says otherwise",
                UPSTREAM_PLATFORM,
            )
        self._job_listeners.append(listener)
        self._arm_jobs()

    async def current_trays(self) -> dict[TrayRef, TrayReading]:
        """Every machine's trays as last reported, keyed by reference, in tray order.

        One mapping across every followed printer rather than one per machine: `TrayRef`
        orders by printer first, so the flat mapping is already grouped and every caller —
        the reconciliation pass, the Printer tab — reads it the way it always did.

        A tray whose sensor is missing, unavailable or malformed is *omitted*, never
        reported empty: absence of data and absence of a spool are different facts, and
        conflating them would unmount a spool because a sensor blinked (docs/03 §3.8).
        """
        readings: dict[TrayRef, TrayReading] = {}
        for tray, entity_id in sorted(self._entity_by_tray.items()):
            reading = read_tray(tray, self._hass.states.get(entity_id))
            if reading is not None:
                readings[tray] = reading
        return readings

    @callback
    def detach(self) -> None:
        """Stop listening — trays and jobs both. Idempotent, because it runs twice on a
        clean unload.

        The composition root calls it at the top of `async_unload_entry` — Home Assistant
        runs `async_on_unload` callbacks only after that function returns, and a tray
        change in the gap would reach a closed database — and the registration made with
        `entry.async_on_unload` then runs it again, kept as the safety net for the
        setup-failure paths that never reach unload.
        """
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self._unsubscribe_jobs is not None:
            self._unsubscribe_jobs()
            self._unsubscribe_jobs = None
        if self._unsubscribe_weights is not None:
            self._unsubscribe_weights()
            self._unsubscribe_weights = None
        if self._unsubscribe_status is not None:
            self._unsubscribe_status()
            self._unsubscribe_status = None
        if self._unsubscribe_objects is not None:
            self._unsubscribe_objects()
            self._unsubscribe_objects = None
        # The registry watcher and its debouncer die with the rest. A gateway that went on
        # re-discovering after unload would rebuild indexes nobody reads and notify
        # listeners whose runtime has been closed — and `async_shutdown` is what stops a
        # timer already ticking from firing into that.
        if self._unsubscribe_registry is not None:
            self._unsubscribe_registry()
            self._unsubscribe_registry = None
            self._rediscovery.async_shutdown()
        self._listeners.clear()
        self._job_listeners.clear()
        self._discovery_listeners.clear()
        # Held observations die with the subscription that collected them. A reload builds
        # a new gateway, and a plan carried across it would describe a job nobody is
        # watching any more.
        self._observations.clear()
        self._started.clear()

    # -- trays -------------------------------------------------------------------------

    @callback
    def _on_tray_state_change(self, event: Event[EventStateChangedData]) -> None:
        """Runs inside Home Assistant's event loop, so it must never raise.

        `read_tray` is total — every malformed shape becomes `None` — and delivery happens in
        a background task, where a failing use case is logged instead of unwinding the
        bus dispatch.
        """
        tray = self._tray_by_entity.get(event.data["entity_id"])
        if tray is None:  # unreachable: the tracker watches only resolved entities
            return
        reading = read_tray(tray, event.data["new_state"])
        if reading is None:
            return
        self._hass.async_create_background_task(
            self._deliver(reading), name=f"filament_ledger tray {tray.slot} change"
        )

    async def _deliver(self, reading: TrayReading) -> None:
        for listener in list(self._listeners):
            try:
                await listener(reading)
            except Exception:
                LOGGER.exception("tray listener failed for %s", reading)

    # -- jobs --------------------------------------------------------------------------

    @callback
    def _on_job_event(self, event: Event[dict[str, Any]]) -> None:
        """Runs inside Home Assistant's event loop, so it must never raise.

        The device id is what says which machine spoke, and it is the only thing on the
        payload that does. An id in no followed machine's place is passed over — an AMS
        device, which fires nothing today, or a printer discovery could not name.

        Every reader below is total — an unavailable sensor becomes `None`, never a zero —
        and delivery happens in a background task, same as the trays.
        """
        device_id = event.data.get("device_id")
        printer = self._printer_by_device.get(device_id) if isinstance(device_id, str) else None
        if printer is None:
            return
        translated = self._translate_job_event(printer, event.data.get("type"))
        if translated is None:
            return
        self._hass.async_create_background_task(
            self._deliver_job(translated), name=f"filament_ledger job event on {printer}"
        )

    async def _deliver_job(self, event: PrintEvent) -> None:
        for listener in list(self._job_listeners):
            try:
                await listener(event)
            except Exception:
                LOGGER.exception("print listener failed for %s", type(event).__name__)

    def _plan_at_ending(self, printer: PrinterSerial) -> dict[Feed, Grams] | None:
        """The per-tray breakdown a finishing job is charged with, or `None`.

        The held reading first: it is the last one published *during* this job, and the
        start discarded whatever preceded it.

        **With nothing held, the answer depends on whether this gateway saw the job
        begin**, because the two absences mean opposite things:

        - *We watched it start.* Then nothing has been published since the start, and the
          sensor still carries the figures of the job before this one. Reading it live
          would charge this print with its predecessor's plan — the exact defect this
          whole mechanism exists to end. The honest answer is `None`, and UC-04's
          missing-figure branch opens a review. A re-print whose figures *equal* its
          predecessor's looks exactly like this from here — the sensor is rewritten with
          the same values and announces nothing — which is why `_on_objects_state_change`
          reads it at the parse edge and leaves the reading held for this branch to find.
        - *We did not.* A config-entry reload — which every options change performs — or a
          restart mid-print builds a new gateway, and
          `async_track_state_change_event` only ever fires for *future* changes. So the
          held reading is empty while the correct plan is sitting in `hass.states` right
          now, published during a job this process was not alive for. Reading it live is
          a strict improvement: the sensor has been updated during this job, so it yields
          either this job's real figures or the shape-B nothing that was already
          tolerated. Without this branch a reload mid-print silently reports no usage,
          which is the very failure being fixed, reintroduced by the fix.

        Seeding the held reading at subscription time would answer the same case, and is
        deliberately not done: it would freeze a setup-time snapshot that the tracker
        immediately supersedes anyway, and it would still need the distinction above to
        avoid adopting a stale plan as though it had been observed. One live read, at the
        one moment the figure is consumed, is the same information later and in one place.
        """
        held = self._observations.get(printer)
        if held is not None:
            return held.plan
        if printer in self._started:
            return None
        state = self._sensor_state(printer, "print_weight")
        if state is None:
            return None
        observation = tray_plan(printer, state, self._ams_labels(printer))
        return observation.plan if observation is not None else None

    @callback
    def _on_weight_state_change(self, event: Event[EventStateChangedData]) -> None:
        """Keep the last per-tray breakdown this machine actually published.

        Runs inside Home Assistant's event loop, so it must never raise: `tray_plan` is
        total, and nothing here awaits or writes.

        **This exists because the sensor cannot be read at an instant.** Measured on the
        reference machine's recorder rows (docs/12-field-notes.md, 2026-08-08): the
        sensor is republished in occasional bursts — about eight over the three hours of
        one 220-layer print — and each burst is a *pair* of rows one to four seconds
        apart, the state value unchanged, one carrying the breakdown
        (`AMS 1 Tray 1: 31.33`) and one carrying no tray key at all. Sampling when a job
        ends therefore returned the breakdown or nothing depending on which half of a
        pair the event landed beside — that 220-layer two-colour print was charged
        nothing.

        So a shape without tray keys is treated as **a non-observation, never a
        correction**: it leaves whatever was last seen standing. The sensor going
        unavailable is the same silence. Only a reading that speaks the per-tray dialect
        replaces the held one — in `_observe`, which is shared with the parse edge below
        because a change of this sensor is *one* of the two ways a reading reaches this
        gateway, and since 2026-09-03 no longer the only one.
        """
        printer = self._printer_by_weight.get(event.data["entity_id"])
        if printer is None:  # unreachable: the tracker watches only resolved entities
            return
        state = event.data["new_state"]
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return
        self._observe(printer, state)

    @callback
    def _on_objects_state_change(self, event: Event[EventStateChangedData]) -> None:
        """The parse edge: this job's 3MF has just been read, so read the weight sensor now.

        Runs inside Home Assistant's event loop, so it must never raise — every reader
        here is total, and `_observe` is the same one the weight path runs.

        **This exists because a re-print with exactly the previous print's figures
        publishes no weight change at all.** Upstream parses the new file, computes the
        same plan, and writes the `print_weight` sensor with the same state and the same
        attributes — and Home Assistant emits no `state_changed` for an identical write.
        So `_on_weight_state_change` never runs, the start has already discarded the held
        reading, `_plan_at_ending` finds nothing held for a machine it watched start, and
        the job reaches the review queue with no figures. Measured on the reference
        instance (docs/12-field-notes.md, 2026-09-03): not one `print_weight` recorder row
        between 15:17:41Z and 19:19:30Z, although upstream logged
        `AMS Tray 2: 7.22m | 21.88g` for the re-print at 18:42:08Z.

        `printable_objects` is the signal that does fire. Upstream clears it to `0` when a
        print starts and sets it to the object count right after the FTP parse, in the
        same coordinator refresh that writes the per-tray weights — `0` at 18:41:49Z and
        `1` at 18:42:08Z for that re-print. So the moment its count rises above zero the
        weight sensor beside it carries this job's plan, and it is read live *at that
        instant* rather than waited for. The cover-image entity changes at the parse too
        and is deliberately not used: it changes three times per print, one of them a
        cloud cover download that precedes the parse.

        A count of zero is the clearing; `unavailable`, `unknown` and anything that is not
        an integer are silence; and a weight sensor that is silent at the edge is left to
        its own change. The reading goes through `_observe` exactly as a weight change
        does, so a plan the weight path already holds is not forwarded twice, and one it
        never saw is held and forwarded as if the sensor had announced it.
        """
        printer = self._printer_by_objects.get(event.data["entity_id"])
        if printer is None:  # unreachable: the tracker watches only resolved entities
            return
        new_state = event.data["new_state"]
        if new_state is None or new_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return
        try:
            count = int(new_state.state)
        except ValueError:
            LOGGER.debug(
                "printable_objects reads %r, which is not an object count", new_state.state
            )
            return
        if count <= 0:
            return
        weight = self._sensor_state(printer, "print_weight")
        if weight is None:
            return
        self._observe(printer, weight)

    def _observe(self, printer: PrinterSerial, state: State) -> None:
        """Hold, forward and announce one weight-sensor reading, whichever path obtained it.

        **The dedupe key is the whole observation.** The plan now carries the direct
        feed's figure beside the trays' (`tray_plan`), so a reading whose trays stand
        still while the external spool moves is a new observation by the same comparison
        that catches a tray moving. The same comparison is what lets the two paths overlap
        safely: a weight change and a parse edge reading the same sensor moments apart
        hold and forward it once.
        """
        observation = tray_plan(printer, state, self._ams_labels(printer))
        if observation is None or self._observations.get(printer) == observation:
            return
        self._observations[printer] = observation
        # Held *and* persisted, since 2.6.1. Holding alone was enough only while every job
        # was guaranteed an ending to report on: a connection that goes quiet across the
        # finish leaves the row open, and these figures then die with the process or are
        # overwritten by the next print. The reference instance lost 62.23 g that way —
        # published, held, and never written anywhere the user could see.
        #
        # Only a plan that names a position travels. An observation whose plan is empty
        # is the printer naming neither a tray nor its direct feed, and
        # `PrintPlanObserved` refuses it rather than let a blank overwrite a real reading
        # on the row.
        if observation.plan:
            self._hass.async_create_background_task(
                self._deliver_job(
                    PrintPlanObserved(
                        printer=printer,
                        plan=dict(observation.plan),
                        name=self._job_name(printer),
                        # The same reading the starts carry, for the same question: the
                        # receiver must be able to tell a stale open row that these
                        # figures are not its own (`TrackPrintJob._plan_observed`).
                        printer_started_at=self._moment(printer, "start_time"),
                    )
                ),
                name=f"filament_ledger plan {printer}",
            )
        # The warning is raised here rather than inside the translation, so it fires once
        # per *new* observation. Inside, it would repeat on every republish for the length
        # of a print, which is how a real warning becomes scenery.
        for key in observation.unknown_positions:
            LOGGER.warning(
                "printer %s reports a figure under %r, which names no position this "
                "ledger can hold; the grams are not charged. Please report this key — it "
                "is a shape from a machine nobody here has",
                printer,
                key,
            )

    @callback
    def _on_status_state_change(self, event: Event[EventStateChangedData]) -> None:
        """The inferred lifecycle: a level moved, so ask what the machine is doing now.

        Runs inside Home Assistant's event loop, so it must never raise — both builders are
        assembled from the same total readers the bus path uses, and delivery happens in a
        background task exactly as it does there.

        **Only a transition counts**, and the transition is only the trigger. What is
        *reported* is read off the level afterwards, which is what makes this pass converge
        rather than merely react: an edge that was missed is repaired by the next unrelated
        edge, because every one of them re-reads the same truth. The bus events remain the
        fast path; this is the contract.

        Two questions, asked in this order and for a reason:

        - **Did it stop?** Answered from `print_status` alone (`_DERIVED_OUTCOMES`), because
          only that vocabulary tells a finish from a failure. `stage` reaches `idle` for
          both, and closing a failed print as `FINISHED` would skip the review its owner
          needs — so a `stage` change simply never matches here and falls through to the
          second question.
        - **Is it running something the ledger has no row for?** Answered from the level by
          `derived_start`, which is bounded by `PrintStarted.derived` on the far side.

        A `finish → offline → finish` bounce *is* two arrivals, and the reference machine
        did it five times in the ten minutes after one print ended. That is not filtered
        here, because filtering it would need this callback to remember what it already
        reported and a reload would forget. It is answered where the answer is durable
        instead: a derived ending may only close a running job and a derived start may only
        open one the ledger does not hold, so the first arrival does the work and every
        later one finds nothing to do.
        """
        printer = self._printer_by_status.get(event.data["entity_id"])
        if printer is None:  # unreachable: the tracker watches only resolved entities
            return
        old_state = event.data["old_state"]
        new_state = event.data["new_state"]
        if new_state is None:
            return
        if old_state is not None and old_state.state == new_state.state:
            return
        outcome = _DERIVED_OUTCOMES.get(new_state.state)
        if outcome is not None:
            self._hass.async_create_background_task(
                self._deliver_job(self._derived_ending(printer, outcome)),
                name=f"filament_ledger derived ending on {printer}",
            )
            return
        start = self.derived_start(printer)
        if start is None:
            return
        self._hass.async_create_background_task(
            self._deliver_job(start), name=f"filament_ledger derived start on {printer}"
        )

    def derived_start(self, printer: PrinterSerial) -> PrintStarted | None:
        """That machine's print in progress as its levels read *right now*, or `None`.

        The mirror of `derived_ending`, and it exists for the mirror reason. Upstream guards
        `event_print_started` with `previous_gcode_state != "unknown"` exactly as it guards
        the finish, and a reconnection resets that to `unknown` — so a machine whose
        connection drops before its own start announces nothing, no row is opened, and the
        ending that follows finds nothing to close and is discarded. The whole print, and
        every gram it consumed, disappears in silence. `PrintStarted.derived` carries the
        measurements.

        Reading a level is only safe because a derived start cannot duplicate a job: a
        machine prints for hours and reads `printing` throughout, and every answer here is
        discarded unless the ledger independently holds *no* row for the print it names
        (`TrackPrintJob._started`). This is the same bargain the ending path makes, taken
        from the other end.

        **`plan` is `None`, and the held observation is deliberately left alone.** An
        announced start clears `_observations` and joins `_started`, because it knows the
        sensor still carries the previous job's figures. This one knows the opposite: the
        job has been running for some unknown while, so the weight sensor has already been
        republished *during* it, and the figures standing there are this print's own. Not
        touching either piece of state is what routes `_plan_at_ending` into its live-read
        branch — the branch written for a reload mid-print, which is the same situation
        arrived at by a different road.
        """
        if not self._is_printing(printer):
            return None
        return PrintStarted(
            name=self._job_name(printer),
            printer=printer,
            plan=None,
            printer_started_at=self._moment(printer, "start_time"),
            derived=True,
        )

    def _is_printing(self, printer: PrinterSerial) -> bool:
        """Whether this machine has a print in progress, by either level that can say so.

        `stage` first, because its vocabulary is the specific one: `printing` means exactly
        that, and the `paused_*` family is a print that is still a print. `print_status`
        answers the same question in `gcode_state`'s coarser words and is consulted when the
        first said nothing — an unavailable sensor is silence here, never a denial.

        Neither sensor can say `printing` about an idle machine, so consulting both widens
        what is *available* without widening what is claimed. `_PRINTING_STAGE` explains why
        the stages that merely happen during a print are refused.
        """
        stage = self._text_state(printer, "stage")
        if stage is not None and (
            stage == _PRINTING_STAGE or stage.startswith(_PAUSED_STAGE_PREFIX)
        ):
            return True
        status = self._text_state(printer, "print_status")
        return status is not None and status in _RUNNING_STATUSES

    def derived_ending(self, printer: PrinterSerial) -> PrintEnded | None:
        """That machine's ending as its status sensor reads *right now*, or `None`.

        The level, deliberately — where `_on_status_state_change` reads the arrival. This
        is the reconciliation question rather than the live one: *the printer is sitting on
        a finished print, is the ledger still holding it open?* Startup is the caller that
        has to ask it, because a machine that stopped while Home Assistant was down
        transitioned in front of nobody, and the port's own contract is that the printer
        does not replay what happened while nothing was listening.

        Reading a level is only safe because a derived ending cannot open a job: an idle
        machine reads `finish` all day, and every answer here is discarded unless the
        ledger independently holds a running row for that printer.
        """
        state = self._sensor_state(printer, "print_status")
        if state is None:
            return None
        outcome = _DERIVED_OUTCOMES.get(state.state)
        if outcome is None:
            return None
        return self._derived_ending(printer, outcome)

    def _derived_ending(self, printer: PrinterSerial, outcome: PrintJobState) -> PrintEnded:
        """One inferred ending, read through the very same sensors the bus path reads.

        Identical to `_translate_job_event`'s ending in every figure — the counters, the
        plan, the machine's own timestamps — and different in exactly one field. Sharing
        the readers is the point: a second path that sampled the printer differently would
        charge a different number depending on which signal happened to win.
        """
        return PrintEnded(
            outcome=outcome,
            name=self._job_name(printer),
            printer=printer,
            layer_reached=self._layer(printer, "current_layer"),
            total_layers=self._total_layers(printer),
            progress=self._progress(printer),
            reported_usage=self._plan_at_ending(printer),
            raw_gcode_state=self._text_state(printer, "print_status"),
            raw_print_error=self._error_code(printer),
            printer_started_at=self._moment(printer, "start_time"),
            printer_ended_at=self._moment(printer, "end_time"),
            derived=True,
        )

    def _translate_job_event(self, printer: PrinterSerial, event_type: object) -> PrintEvent | None:
        """One machine's bus event into domain terms, reading that machine's sensors.

        Every figure comes from the sensors of the printer the device id resolved to, which
        is the whole of what makes two machines printing at once safe: a reading taken from
        whichever job sensor discovery happened to keep would put one printer's layer count
        and one printer's grams on the other printer's job.

        The counters — layers, progress, error, the job name — are captured *now* because
        the ending is the last moment they describe this job: they reset when the next
        print starts. **The per-tray breakdown is not among them.** It is the reading held
        by `_on_weight_state_change`, for the two measured reasons stated there and here:
        the sensor flickers, and it is republished *after* the start event rather than
        before it.
        """
        if event_type == EVENT_PRINT_STARTED:
            # A new job inherits nothing. Upstream updates the weight sensor about
            # three-quarters of a minute *after* the start fires — measured: a job that
            # started at 13:49 saw its sensor update at 13:49:45 — so whatever stands
            # there now is the *previous* job's plan, and keeping it is how a 937-layer
            # print got charged the 2.1 g of the print before it. The plan is therefore
            # not known yet, and stays that way until this job's own reading arrives.
            #
            # **A republish landing in that gap would be held**, and it would be the old
            # job's figures. The measurements show no republish there (none between
            # 11:44:17 and the next job's 13:49:45), and the case is self-correcting
            # because the ending consumes the *last* good reading: the real plan arrives
            # later in the job and overwrites the stale one. It would only bite a print
            # that ended before its own plan was ever published — which lands in
            # `_plan_at_ending`'s honest-absence branch anyway, one job's figures being
            # wrong in the same direction the review queue exists to catch.
            self._observations.pop(printer, None)
            self._started.add(printer)
            return PrintStarted(
                name=self._job_name(printer),
                printer=printer,
                plan=None,
                printer_started_at=self._moment(printer, "start_time"),
            )
        outcome = _OUTCOMES.get(event_type) if isinstance(event_type, str) else None
        if outcome is None:
            return None  # event_print_error and anything upstream adds later
        return PrintEnded(
            outcome=outcome,
            name=self._job_name(printer),
            printer=printer,
            layer_reached=self._layer(printer, "current_layer"),
            total_layers=self._total_layers(printer),
            progress=self._progress(printer),
            reported_usage=self._plan_at_ending(printer),
            raw_gcode_state=self._text_state(printer, "print_status"),
            raw_print_error=self._error_code(printer),
            printer_started_at=self._moment(printer, "start_time"),
            printer_ended_at=self._moment(printer, "end_time"),
        )

    def _sensor_state(self, printer: PrinterSerial, key: str) -> State | None:
        discovered = self._printers.get(printer)
        entity_id = discovered.sensors.get(key) if discovered is not None else None
        if entity_id is None:
            return None
        state = self._hass.states.get(entity_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        return state

    def _job_name(self, printer: PrinterSerial) -> str:
        """The running job's name, from the sensor that names *this* print first.

        **`subtask_name` leads, because it is the one sensor already describing the print
        that is starting when the start fires.** Measured on the reference instance's
        recorder against `ha-bambulab`'s debug log (docs/12-field-notes.md, 2026-09-03):
        at the start event of a print at 15:17:33Z, `subtask_name` read `Professional
        lab_Smart print AMS lite spool adapter PLA_PETG` — the cloud task fetch writes it
        about two seconds *before* the event — and `gcode_file` read the same name with
        its `.3mf` extension, while `gcode_file_downloaded` still read `696790-P1 -TIE
        avenger.gcode`, the *previous* print, and kept reading it until 15:17:51Z.
        Upstream rewrites that sensor only after its FTP thread has parsed the new 3MF,
        ten to twenty seconds after `event_print_started`; and pybambu fires the event
        synchronously while it processes the MQTT message, before any entity is
        refreshed, so at the bus event every other sensor holds the previous message's
        values. Preferring the downloaded file — which v2.5 did, for being the form every
        historical row was named with — therefore stored every job under the name of the
        print before it.

        **`gcode_file` is the second answer**, in the slicer's own form. It is what a Home
        Assistant restart mid-print restores while `gcode_file_downloaded` stays
        `unavailable` until the next download (2026-08-11), and between prints it can
        read the literal `unknown`, which is silence here.

        **`gcode_file_downloaded` is the last sensor consulted.** Its `NNNNNN-name.gcode`
        form is the identity every row written before this reader was corrected carries
        — `display_job_name` still strips the prefix, which is the cached file's byte
        size rather than a task id — so it remains the answer for a machine whose other
        two sensors are silent, and nothing more.

        Every step refuses a blank or whitespace answer and the literal `unknown` a name
        sensor parks on between prints (`subtask_name` at 18:20:11 on 2026-08-11,
        `gcode_file` on 2026-09-03), so no job is ever named the empty string or the word
        *unknown* while claiming a sensor spoke. `_spoken_name` says which of the two
        readers refuses which spelling. Only when all three are silent does this reader
        answer `UNKNOWN_JOB_NAME` — the same under-claim every reader here applies, and
        never an exception.
        """
        for key in ("subtask_name", "gcode_file", "gcode_file_downloaded"):
            name = self._spoken_name(printer, key)
            if name is not None:
                return name
        return UNKNOWN_JOB_NAME

    def _spoken_name(self, printer: PrinterSerial, key: str) -> str | None:
        """One name sensor's answer, verbatim — or `None` when it named nothing.

        `_sensor_state` already drops an absent or `unavailable` sensor and the bare
        `unknown` literal, which is `STATE_UNKNOWN` byte for byte. What is left to refuse
        here is the padded and cased spellings of the same word and a whitespace-only
        answer, checked once so that no step of `_job_name` depends on which of the two
        readers caught a given shape. The name returned is *not* stripped: it is the
        identity the row is stored under and correlated by, kept as the printer said it.
        """
        state = self._sensor_state(printer, key)
        if state is None:
            return None
        spoken = state.state.strip()
        if not spoken or spoken.lower() == STATE_UNKNOWN:
            return None
        return state.state

    def _text_state(self, printer: PrinterSerial, key: str) -> str | None:
        state = self._sensor_state(printer, key)
        return state.state if state is not None else None

    def _layer(self, printer: PrinterSerial, key: str) -> int | None:
        state = self._sensor_state(printer, key)
        if state is None:
            return None
        try:
            value = int(state.state)
        except ValueError:
            LOGGER.debug("%s reads %r, which is not a layer count", key, state.state)
            return None
        return value if value >= 0 else None

    def _total_layers(self, printer: PrinterSerial) -> int | None:
        """Zero total layers is reported before a file is sliced — unknown, not a total."""
        value = self._layer(printer, "total_layers")
        return value if value is not None and value >= 1 else None

    def _remaining_minutes(self, printer: PrinterSerial) -> int | None:
        """How much longer the job in progress has, in whole minutes — or `None`.

        **The sensor names its own unit, and this reader converts by it.** On the
        reference instance the upstream sensor speaks decimal hours — measured
        2026-08-09: state `"6.35"`, `unit_of_measurement: "h"` — so a reader assuming
        whole minutes choked on every real print and this figure never reached the
        screen. Every duration unit Home Assistant defines converts here — days, hours,
        minutes, seconds, milliseconds, microseconds — spelling and case normalised
        first. A sensor declaring **no unit at all** is read as minutes, the reader's
        original assumption; a sensor declaring a unit the table does not hold is
        dropped instead, because a figure converted by a guessed unit is confidently
        wrong where a dash is merely silent — the module's under-claim rule again. The
        result rounds to the nearest whole minute — the finest grain the screen shows —
        and a figure past a year is refused as noise no real countdown could mean.

        **Zero is read as "no job", not as "any moment now".** Upstream parks this sensor
        at zero between prints, so a machine that finished last Tuesday reports the same
        zero as one whose last layer is going down — and of the two readings that a `0 min`
        on screen could mean, the idle one is far more often the true one and is the one
        that would be a lie about a printer nobody is standing at. The cost is the final
        sub-minute of a real print, which shows a dash instead of a countdown. That is the
        same rule `_total_layers` applies to a file that is not sliced yet: under-claim.

        A negative figure is upstream noise, and anything unparseable is dropped the way
        `_layer` drops it — this reader is total, like every other one here.
        """
        state = self._sensor_state(printer, "remaining_time")
        if state is None:
            return None
        unit = str(state.attributes.get("unit_of_measurement") or "").strip().lower()
        scale = _MINUTES_PER_DECLARED_UNIT.get(unit)
        if scale is None:
            LOGGER.debug("remaining_time declares %r, a unit this reader does not know", unit)
            return None
        try:
            minutes = round(float(state.state) * scale)
        # A reading of "nan" or "inf" parses as a float but has no whole-minute reading,
        # so `round` refusing it lands here with everything that never parsed at all.
        except ValueError, OverflowError:
            LOGGER.debug("remaining_time reads %r, which is not a duration", state.state)
            return None
        if minutes > _MINUTES_IN_A_YEAR:
            LOGGER.debug(
                "remaining_time reads %r %s, which no real countdown means", state.state, unit
            )
            return None
        return minutes if minutes > 0 else None

    def _moment(self, printer: PrinterSerial, key: str) -> datetime | None:
        """One of the printer's own timestamps, or `None` when it cannot be trusted.

        A timestamp sensor carries an ISO-8601 instant. A value that does not parse is
        dropped, and so is one carrying **no offset**: a naive datetime names a wall clock
        rather than an instant, and this boundary has no business deciding which clock. It
        would also be uncomparable with everything else the domain holds, so refusing it
        here is what keeps the readers total rather than moving the failure inward.
        """
        state = self._sensor_state(printer, key)
        if state is None:
            return None
        try:
            moment = datetime.fromisoformat(state.state)
        except ValueError:
            LOGGER.debug("%s reads %r, which is not an ISO-8601 instant", key, state.state)
            return None
        if moment.tzinfo is None:
            LOGGER.debug("%s reads %r, which names no offset; skipped", key, state.state)
            return None
        return moment

    def _progress(self, printer: PrinterSerial) -> Percentage | None:
        state = self._sensor_state(printer, "print_progress")
        if state is None:
            return None
        try:
            return Percentage.of(state.state)
        # PEP 758 (Python 3.14): an unparenthesized pair catches either exception.
        # This is the formatter's canonical form, not the Python 2 `except A as B`.
        except InvalidValueError, ArithmeticError:
            LOGGER.debug("print_progress reads %r, which is not a percentage", state.state)
            return None

    def _error_code(self, printer: PrinterSerial) -> int | None:
        """The verbatim integer off the error sensor's attributes, when one is exposed.

        The binary state itself carries no code, and a code is never invented from it.
        """
        state = self._sensor_state(printer, "print_error")
        if state is None:
            return None
        code = state.attributes.get("code")
        if isinstance(code, int) and not isinstance(code, bool):
            return code
        return None

    def _printer_error(self, printer: PrinterSerial) -> PrinterError | None:
        """The error sensor as a pair, or `None` when the sensor is absent or unavailable.

        An absent sensor is not a healthy printer — it is a printer that did not say — so
        it serialises as null rather than as `active: false`.
        """
        state = self._sensor_state(printer, "print_error")
        if state is None:
            return None
        return PrinterError(active=state.state == STATE_ON, code=self._error_code(printer))
