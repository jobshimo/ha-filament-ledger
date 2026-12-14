"""Identity types.

All of these are strings underneath. They are distinct types so that passing a `ReviewId`
where a `SpoolId` belongs is a type error rather than a silent lookup miss — which is the
entire argument for `mypy --strict` in docs/11-development.md §11.3.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import NewType

from ..error import InvalidValueError

SpoolId = NewType("SpoolId", str)
MovementId = NewType("MovementId", str)
PrintJobId = NewType("PrintJobId", str)
ReviewId = NewType("ReviewId", str)

# A tray is numbered from one by the machine itself; there is no tray 0. **No upper bound is
# stated, since v2.10**, for `MIN_AMS_INDEX`'s reason: how many trays a unit has is the
# unit's business. Until then this read `MAX_AMS_SLOT = 4`, which was true of every AMS the
# ledger had met and false of the first one it had not — the P3C's AMS 3P reports seven
# trays and the H3C's nine, and a ceiling here refused every one of them past the fourth.
# What a given unit actually has is discovery's answer (`DiscoveredPrinter.ams_slots`).
MIN_AMS_SLOT = 1

# An AMS unit is numbered from one by the machine itself; there is no AMS 0. No upper bound
# is stated, because how many units a printer can carry is the machine's business and a
# ceiling invented here would refuse a real tray on a machine nobody has tested yet.
MIN_AMS_INDEX = 1

# A direct feed is numbered from one, and a printer has at most two. **The ceiling is stated
# here where the AMS's is not, because upstream states it too**: `ha-bambulab` models exactly
# two holders per machine — `external_spool[0]` and `external_spool[1]`, reported under the
# active-tray indexes 255 and 254 — and a dual-nozzle printer (X2D/H2D/H2C) has both of them
# physically bolted on. Three would name a position no machine in the range has.
MIN_EXTERNAL_HOLDER = 1
MAX_EXTERNAL_HOLDER = 2


def new_spool_id() -> SpoolId:
    return SpoolId(str(uuid.uuid4()))


def new_movement_id() -> MovementId:
    return MovementId(str(uuid.uuid4()))


def new_print_job_id() -> PrintJobId:
    return PrintJobId(str(uuid.uuid4()))


def new_review_id() -> ReviewId:
    return ReviewId(str(uuid.uuid4()))


@dataclass(frozen=True, order=True, slots=True)
class SlotIndex:
    """An AMS tray position, numbered from one as the unit numbers it.

    A value object rather than a bare `int` because it is used as a dictionary key in
    `PendingReview` (docs/02-domain-model.md §2.3), and because slot 0 is not a thing that
    exists. Slot 9 is, since the H3C: the ceiling is the unit's, not this type's.
    """

    value: int

    def __post_init__(self) -> None:
        if self.value < MIN_AMS_SLOT:
            msg = f"AMS slot must be >= {MIN_AMS_SLOT}, got {self.value}"
            raise InvalidValueError(msg)

    def __str__(self) -> str:
        return str(self.value)


@dataclass(frozen=True, order=True, slots=True)
class PrinterSerial:
    """Which machine — the serial the printer reports about itself.

    A value object rather than a bare `str` for the reason every identity here is one: it
    is a dictionary key and a component of `TrayRef`, and a `SpoolId` landing in that
    position must be a type error rather than a tray that matches nothing.

    Ordered, because `TrayRef` is ordered and a reference cannot sort without its first
    component sorting. Blank is refused: a serial that names no machine is the one value
    that could never be resolved back to a printer.
    """

    value: str

    def __post_init__(self) -> None:
        if not self.value.strip():
            msg = "PrinterSerial cannot be blank"
            raise InvalidValueError(msg)

    def __str__(self) -> str:
        return self.value


# The printer a ledger has always talked to but never recorded the serial of. Written by
# migration 0007 into every row that predates the three-part reference, and by the panel
# when no printer has been discovered at all.
#
# **Accepted rather than refused, which is the opposite of `ABSENT_TAG_SENTINEL` below,
# and the difference is the point.** Sixteen zeros denotes the *absence* of a tag, so
# treating it as an identity would merge every untagged spool into one. This sentinel
# denotes a real machine whose name is unknown — a single-printer ledger has exactly one
# printer, so every row carrying it belongs to the same one, and the uniqueness of a tray
# holds under it exactly as it holds under a real serial. It is a name, not a gap.
#
# **That argument is why it names at most one live machine.** It is sound only while there
# is one machine for it to mean, so discovery hands it to a printer whose serial it could
# not read only when that printer is the only one there is; with several, an unnamed machine
# is not followed, because two machines answering to one name is precisely the merge this
# sentinel is safe from being (`bambu_gateway._resolve_names`).
#
# Public because the whole boundary shares the fact: the migration writes it, the gateway
# replaces it once discovery resolves a real serial, and the panel falls back to it while
# there is no printer to ask.
UNIDENTIFIED_PRINTER = PrinterSerial("UNIDENTIFIED")


@dataclass(frozen=True, order=True, slots=True)
class AmsIndex:
    """Which AMS unit, numbered as the printer numbers it — `AMS 1 Tray 4` is index 1.

    Distinct from the AMS unit's own serial, which the entity registry carries and which
    nothing here needs: the ordinal is what the printer reports its trays under, and it is
    the half of the reference a user can point at on the machine.
    """

    value: int

    def __post_init__(self) -> None:
        if self.value < MIN_AMS_INDEX:
            msg = f"AMS index must be >= {MIN_AMS_INDEX}, got {self.value}"
            raise InvalidValueError(msg)

    def __str__(self) -> str:
        return str(self.value)


@dataclass(frozen=True, order=True, slots=True)
class HolderIndex:
    """Which of a printer's direct feeds — the spool holder beside the AMS — numbered 1..2.

    A value object rather than a bare `int` for `SlotIndex`'s reason: it is a component of
    `ExternalFeed` and `ExternalSpool`, it is part of a dictionary key, and holder 0 and
    holder 5 are not things that exist. Bounded where `AmsIndex` is not, because the bound
    is the machine's rather than this ledger's — see `MAX_EXTERNAL_HOLDER`.

    Ordered, so that a printer's two holders sort in the order a reader points at them, and
    so `ExternalFeed` can order itself out of its parts.

    **One-based, unlike the index upstream reports it under.** `ha-bambulab` answers
    `ams_index = 255` for the first holder and `254` for the second, off a zero-based
    `external_spool` list; the ledger numbers what a user can count on the machine, the way
    `AmsIndex` numbers what the printer prints on its own labels.
    """

    value: int

    def __post_init__(self) -> None:
        if not MIN_EXTERNAL_HOLDER <= self.value <= MAX_EXTERNAL_HOLDER:
            msg = (
                f"external holder must be {MIN_EXTERNAL_HOLDER}..{MAX_EXTERNAL_HOLDER}, "
                f"got {self.value}"
            )
            raise InvalidValueError(msg)

    def __str__(self) -> str:
        return str(self.value)


# The holder a caller that names none means. **The default is the same statement migration
# 0010 makes**: every external row that existed before the second holder was representable
# belongs to its machine's first one, because the index it lived under allowed no second.
# Only the storage boundary and the call sites that predate two holders lean on it; the
# gateway, the wire and the repository always state the holder out loud.
FIRST_HOLDER = HolderIndex(MIN_EXTERNAL_HOLDER)


@dataclass(frozen=True, order=True, slots=True)
class TrayRef:
    """Which tray, on which AMS, on which printer — what physically identifies a tray.

    A bare `SlotIndex` was a correct v1 decision and is no longer a true one: two printers
    both have a tray 1, and so do two AMS units on one printer. Every surface that used to
    name a slot names one of these instead — the location a spool is mounted at, the key
    of a job's per-tray usage, the key of a review's per-tray estimate — because a figure
    keyed by an ambiguous name is a figure that lands on the wrong spool the first time a
    second machine appears.

    Ordered, so that every reader — the deduction loop, the review card, the persisted
    JSON — sees one canonical tray order without each imposing its own. Ordering by printer
    first is what makes a listing of several machines' trays group itself.

    **Supported since v2.0.** The gateway resolves every machine the registry describes and
    keys each one's trays under its own serial (docs/05 §5.8), so two printers' trays live
    in one mapping without colliding and nothing has to decide which machine a tray 1 is on.
    """

    printer: PrinterSerial
    ams: AmsIndex
    slot: SlotIndex

    def __str__(self) -> str:
        return f"AMS {self.ams} tray {self.slot} on printer {self.printer}"


@dataclass(frozen=True, slots=True)
class ExternalFeed:
    """A printer's direct feed — the spool holder beside the AMS — as a consumption position.

    The second kind of place a print draws filament from, and until v2.8 the one the
    ledger could name as a *location* (`ExternalSpool`, docs/02 §2.2) but not as a *key*:
    per-tray usage was keyed by `TrayRef` alone, so the figure the printer reports under
    `External Spool` had nowhere to land and was dropped with a warning. Every print fed
    from the holder then ended with no figure at all and opened a review asking the user
    what the machine had already said (docs/12-field-notes.md, 2026-09-06).

    Named after its machine for the reason `ExternalSpool` is: two machines make *the
    external spool* two positions.

    **And named after its holder since v2.9, because one machine can make it two as well.**
    A dual-nozzle printer carries two holders, upstream models exactly two
    (`MAX_EXTERNAL_HOLDER`), and the second one reports its consumption under its own key —
    `External Spool 2`, read verbatim off the live X2D's weight sensor on 2026-09-23. A feed
    keyed by the machine alone would land that figure on the first holder's spool.

    **Sorts after every tray of its own printer, first holder before second.** `TrayRef`
    orders itself and refuses a stranger; this class answers the reflected comparison
    instead, so one `sorted()` over a mixed mapping — the deduction loop, the review card,
    the persisted JSON — still sees one canonical order: a printer's trays by AMS and slot,
    then its holders in the order they are numbered, then the next printer.
    """

    printer: PrinterSerial
    holder: HolderIndex = FIRST_HOLDER

    def __str__(self) -> str:
        """The single-holder sentence stays verbatim for holder 1.

        Every log line, error message and test that predates the second holder reads
        *external spool on printer X*, and a machine with one holder has no second position
        to be told apart from — so only holder 2 earns a numeral.
        """
        if self.holder == FIRST_HOLDER:
            return f"external spool on printer {self.printer}"
        return f"external spool {self.holder} on printer {self.printer}"

    def _key(self) -> tuple[str, int, int, int]:
        return (self.printer.value, 1, self.holder.value, 0)

    @staticmethod
    def _key_of(other: object) -> tuple[str, int, int, int] | None:
        if isinstance(other, ExternalFeed):
            return other._key()
        if isinstance(other, TrayRef):
            return (other.printer.value, 0, other.ams.value, other.slot.value)
        return None

    def __lt__(self, other: object) -> bool:
        key = self._key_of(other)
        return NotImplemented if key is None else self._key() < key

    def __le__(self, other: object) -> bool:
        key = self._key_of(other)
        return NotImplemented if key is None else self._key() <= key

    def __gt__(self, other: object) -> bool:
        key = self._key_of(other)
        return NotImplemented if key is None else self._key() > key

    def __ge__(self, other: object) -> bool:
        key = self._key_of(other)
        return NotImplemented if key is None else self._key() >= key


# Where a print draws filament from: an AMS tray, or the printer's direct feed. The key of
# a job's usage and of a review's estimate since v2.8; every reader that used to take a
# `TrayRef` takes one of these, and the direct feed's own value object says how the two
# still sort as one sequence.
Feed = TrayRef | ExternalFeed


def position_note(feed: Feed) -> str:
    """How a movement note names the position a print drew from: *Slot 3*, *External spool*,
    or *External spool 2*. The single-machine sentence — no serial — for the reason UC-04
    gives: the note is what a user reads in the history, and a serial they never had to
    think about would be noise rather than precision.

    The holder's numeral follows the same rule one level down: a machine with one holder has
    nothing to distinguish, so only the second one is numbered."""
    if isinstance(feed, TrayRef):
        return f"Slot {feed.slot}"
    if feed.holder == FIRST_HOLDER:
        return "External spool"
    return f"External spool {feed.holder}"


# What the printer reports for a tray holding a spool with no readable tag. Sixteen zeros
# is a sentinel for "nothing was read", never a serial — see docs/12-field-notes.md.
# Public because the whole boundary shares the fact: the gateway translates it to `None`
# on the way in, and hydration tolerates it in rows saved before `TagUid` refused it.
ABSENT_TAG_SENTINEL = "0000000000000000"


@dataclass(frozen=True, slots=True)
class TagUid:
    """The UID of one RFID **chip**, read from a spool.

    A chip, not a reel — and the distinction is the whole reason `ReelUid` exists below.
    A Bambu spool carries a tag readable from either side of its hub, and the AMS has only
    two reader boards between four trays: slots 1 and 3 read one side, slots 2 and 4 the
    other. So the *same* reel reports one UID in an odd tray and a different one in an even
    tray. Keying a spool's identity on this value makes a reel that changes tray look like a
    reel that was just unwrapped. See docs/12-field-notes.md.

    Optional on a `Spool`: third-party and refilled spools have none. A reel may own more
    than one of these — see `SpoolRepository.find_by_tag`, which answers with the reel that
    has claimed the chip rather than with whatever row happened to record it first.

    Sixteen zeros is refused outright. The printer reports `0000000000000000` for a tray
    whose spool has no readable tag, so it denotes *absence*, not identity — matching on it
    would merge every untagged spool the owner ever buys into one. The gateway translates
    the sentinel to `None` at the boundary; this check is the backstop that makes the bug
    unrepresentable rather than merely unlikely.
    """

    value: str

    def __post_init__(self) -> None:
        if not self.value.strip():
            msg = "TagUid cannot be blank"
            raise InvalidValueError(msg)
        if self.value == ABSENT_TAG_SENTINEL:
            msg = (
                f"TagUid {ABSENT_TAG_SENTINEL!r} denotes an absent tag, not an identity; "
                f"represent it as None"
            )
            raise InvalidValueError(msg)

    def __str__(self) -> str:
        return self.value


# What the printer reports for a reel it could not identify — the same "nothing was read"
# that `ABSENT_TAG_SENTINEL` denotes, in the thirty-two-character dialect `tray_uuid` speaks.
# Public for the same reason: the gateway translates it to `None` on the way in, and
# hydration tolerates it in rows written before `ReelUid` refused it.
ABSENT_REEL_SENTINEL = "0" * 32
_REEL_UID_LENGTH = 32


@dataclass(frozen=True, slots=True)
class ReelUid:
    """The identity of one physical reel, as the printer knows it — Bambu's `tray_uuid`.

    **This is the field a reel is recognised by**, and `TagUid` is not. A reel's two
    readable sides carry two different chip UIDs, so `tag_uid` answers *which side did the
    AMS see*; `tray_uuid` answers *which reel is this*, and it holds still across trays,
    across removals, and across restarts. It is the value Bambu Studio shows as the spool's
    SN. Measured on the reference machine: one reel reported a single `tray_uuid` over eight
    days in three different trays while its `tag_uid` changed with the tray's parity
    (docs/12-field-notes.md).

    Optional on a `Spool`, and absent for exactly the reels that have no factory RFID to
    ask: third-party reels, refills, and anything the reader could not get a clean read
    from. Those still resolve by `TagUid` when they carry a readable chip, which is why
    both live on the entity rather than one replacing the other.

    Thirty-two zeros is refused for the reason sixteen zeros is: it denotes absence, and an
    absence used as identity merges every unidentifiable reel into one. The length is not
    checked beyond being non-blank — a stricter rule would be this value object deciding
    what the printer is allowed to say, and a firmware that pads differently would then
    lose a real identity to a validation error.
    """

    value: str

    def __post_init__(self) -> None:
        if not self.value.strip():
            msg = "ReelUid cannot be blank"
            raise InvalidValueError(msg)
        if set(self.value) == {"0"}:
            msg = (
                f"ReelUid {self.value!r} denotes an unidentified reel, not an identity; "
                f"represent it as None"
            )
            raise InvalidValueError(msg)

    def __str__(self) -> str:
        return self.value


class TagSource(StrEnum):
    """Who attached the tag — the owner's rule, in two values (docs/14 §14.2).

    > A tag the printer attached is the printer's statement. A tag I typed is mine to
    > change.

    `DETECTED` is only ever written by the register-from-sync path, where the serial came
    off a tray reading; it makes the tag read-only, so the ledger's tag never drifts from
    the physical spool. `MANUAL` is everything else, including every tag that predates
    this column: migration 0003 backfills them all as MANUAL because provenance was never
    recorded, and claiming DETECTED for a tag whose origin nobody knows would be invented
    history. It over-grants edit rights once rather than storing a lie forever.

    Paired with `TagUid` on a `Spool`: both set, or both `None`. A provenance with no tag
    describes nothing, and a tag with no provenance is the gap this enum exists to close.
    """

    MANUAL = "MANUAL"
    DETECTED = "DETECTED"
