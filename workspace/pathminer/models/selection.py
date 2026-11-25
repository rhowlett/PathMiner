# v0.3
"""pathminer.models.selection — the shared selection contract (ARCH-005).

`SelectionModel` is the serialization-neutral vocabulary every layer uses to
describe *what to analyse*: which nets, which to ignore, which pad pairs on
each net, and the per-pair operating overrides a v0.13 selection file carries.
It is the in-memory currency the GUI Investigation browser, the CLI, the
headless runner, and reports all exchange, replacing per-widget copies of
selection state (ARCH-005 objective).

This module defines the domain objects only. It deliberately performs no JSON
parsing, schema validation, or file I/O — that binding lives in the storage /
schema layer (Session 10, ``schema/pcb_net_selection.schema.json``). The field
names and enumerations here mirror that draft-07 schema so a persisted v0.13
net-selection file can be represented by these objects without loss
(Refactor & Development Plan M2: "Import v0.13 net-selection JSON without
loss"). Where the schema permits a combination, this contract permits it too;
it rejects only values the schema itself rejects or that cannot be represented.

Mapping of the v0.13 ``nets.<net>`` object onto this module:

====================================  =========================================
v0.13 JSON                            contract
====================================  =========================================
``nets`` key                          `NetSelection.net_name` (and map key)
``nets.<net>.pairs`` (optional)       `NetSelection.pairs`; ``None`` = absent,
                                      inherit the profile's
                                      ``default_pair_rule`` (v0.13:
                                      ``over.get("pairs", opts["pairs"])``)
``nets.<net>.source`` (optional)      `NetSelection.source`; ``""`` = absent,
                                      v0.13 then uses the net's first terminal
``nets.<net>.explicit_pairs``         `NetSelection.explicit_pairs` (`PairRef`)
``nets.<net>.pair_overrides``         `NetSelection.pair_overrides`, keyed by
                                      the verbatim ``"A>B"`` key, valued by
                                      `OperatingOverride`
====================================  =========================================

File-level ``options`` (fabrication, operating defaults, zone/mesh, report
sections, pair-count warning) are reusable defaults and map onto
`pathminer.models.scenario.AnalysisProfile`; see that module for the table.
``_meta`` and ``_available_nets`` are file-envelope metadata (the schema marks
``_available_nets`` "ignored when reading") and are owned by the storage layer
(Session 10), not this in-memory contract.

Terminal identity is the stable ``REF.PAD`` name (project specification S7.1,
S9.4; e.g. ``"U9.5"``, ``"Q3.S"``) — never a net number, coordinate, or UUID.
A pad pair is written source-first as ``"A>B"`` (schema pattern
``^[^>]+>[^>]+$``), matching v0.13's ``"Z1.SDA>Z2.SDA"`` convention.

Immutability: every container a caller passes in is copied and frozen — lists
become tuples, dicts become `FrozenMap` — so neither the caller's original
object nor anything reachable from the published contract can mutate it. The
`freeze` helper used for that lives here because this is the lowest-level
contract module (scenario/result/job import it).

Layer contract (ARCH-002): imports only the standard library. No Qt, no wx, no
KiCad, no file I/O, no upward pathminer imports.
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field
from enum import Enum
from numbers import Real
from typing import Any, Iterator, Mapping, Optional, Tuple, Type

__all__ = [
    "SelectionError",
    "FrozenMap",
    "freeze",
    "PairRule",
    "ZoneModel",
    "PairRef",
    "OperatingOverride",
    "NetSelection",
    "SelectionModel",
]


class SelectionError(ValueError):
    """A selection contract invariant was violated."""


# ---------------------------------------------------------------------------
# Deep-freeze support shared by every contract module
# ---------------------------------------------------------------------------


class FrozenMap(Mapping):
    """An immutable, hashable, insertion-ordered mapping.

    Built from a *private copy* of its input whose **values are deep-frozen**
    by `freeze` at construction, so neither later mutation of the caller's dict
    nor a mutable object nested inside a supplied value (a caller-owned list or
    dict) can reach the published mapping; it also exposes no mutating method.
    An unsupported mutable value is rejected with a named error rather than
    stored. Keys are left as given (they must be hashable, like any mapping
    key); both string keys — the neutral payload vocabulary — and enum keys —
    used by structural maps such as ``JobState``'s transition table — are
    supported. Equality with any `Mapping` (including a plain ``dict``) compares
    items, so ``FrozenMap({"a": 1}) == {"a": 1}``.

    Because every value is deep-frozen here, any `FrozenMap` instance is
    transitively immutable by construction; `freeze` therefore accepts an
    existing `FrozenMap` as-is without re-inspecting its values.
    """

    __slots__ = ("_data", "_hash")

    def __init__(self, items: Any = (), *, error: Type[Exception] = SelectionError,
                 label: str = "value") -> None:
        data: dict = {}
        for key, value in dict(items).items():
            data[key] = freeze(value, error, f"{label}[{key!r}]")
        object.__setattr__(self, "_data", data)
        object.__setattr__(self, "_hash", None)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("FrozenMap is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("FrozenMap is immutable")

    def __getitem__(self, key: Any) -> Any:
        return self._data[key]

    def __iter__(self) -> Iterator[Any]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __hash__(self) -> int:
        if self._hash is None:
            object.__setattr__(self, "_hash", hash(frozenset(self._data.items())))
        return self._hash

    def __reduce__(self) -> Any:
        return (FrozenMap, (dict(self._data),))

    def __repr__(self) -> str:
        return f"FrozenMap({self._data!r})"


_SCALARS = (type(None), bool, int, float, str, Enum)


def _is_deep_frozen(value: Any) -> bool:
    """Return ``True`` iff *value* is **already** transitively immutable using
    only supported, already-frozen contents — performing no normalization.

    Used to admit a frozen dataclass payload only when every field is itself
    immutable, rather than trusting ``type(value).__dataclass_params__.frozen``:
    ``@dataclass(frozen=True)`` blocks attribute rebinding but a ``list`` or
    ``dict`` field remains mutable in place, so ``frozen=True`` alone does not
    establish deep immutability. Scalars, enums, and `FrozenMap` (whose values
    are deep-frozen at construction) are immutable; a ``tuple``/``frozenset`` is
    immutable only when every element is; a frozen dataclass only when every
    field is. Everything else — plain ``list``/``dict``/``set``, byte buffers,
    non-frozen dataclasses, arbitrary objects — is not.
    """
    if isinstance(value, _SCALARS):
        return True
    if isinstance(value, FrozenMap):
        return True
    if isinstance(value, (tuple, frozenset)):
        return all(_is_deep_frozen(item) for item in value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        params = getattr(type(value), "__dataclass_params__", None)
        if params is not None and params.frozen:
            return all(_is_deep_frozen(getattr(value, f.name))
                       for f in dataclasses.fields(value))
    return False


def freeze(value: Any, error: Type[Exception] = SelectionError,
           label: str = "value") -> Any:
    """Return a deep, immutable copy of *value*, or raise *error*.

    Supported values (the neutral payload vocabulary of every contract):

    - scalars: ``None``, ``bool``, ``int``, ``float``, ``str``, `Enum` members
      (returned as-is; they are immutable);
    - frozen dataclass instances — the contracts themselves — but only when
      every field is **already** immutable (checked with `_is_deep_frozen`,
      not merely ``__dataclass_params__.frozen``); a frozen dataclass that
      still holds a mutable ``list``/``dict`` field is rejected, since it
      cannot be normalized in place without aliasing the caller's object;
    - an existing `FrozenMap` (deep-frozen at construction) — returned as-is;
    - ``list`` / ``tuple`` → ``tuple`` of frozen items;
    - ``set`` / ``frozenset`` → ``frozenset`` of frozen items;
    - any other `Mapping` → `FrozenMap` with string keys and deep-frozen values.

    Anything else (arrays, mutable/aliasing dataclasses, arbitrary objects,
    bytes-like buffers) is rejected with *error* naming *label*: the contracts
    carry references to large arrays, never the arrays themselves (S7.5).
    """
    if isinstance(value, _SCALARS):
        return value
    if isinstance(value, FrozenMap):
        return value
    if isinstance(value, Mapping):
        for key in value:
            if not isinstance(key, str):
                raise error(f"{label} keys must be strings, not {type(key).__name__}")
        return FrozenMap(value, error=error, label=label)
    if isinstance(value, (list, tuple)):
        return tuple(freeze(item, error, f"{label}[{i}]")
                     for i, item in enumerate(value))
    if isinstance(value, (set, frozenset)):
        return frozenset(freeze(item, error, f"{label} item") for item in value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        params = getattr(type(value), "__dataclass_params__", None)
        if params is not None and params.frozen:
            if _is_deep_frozen(value):
                return value
            raise error(
                f"{label} is a frozen {type(value).__name__} but holds a "
                "mutable field; a frozen dataclass is accepted only when all "
                "its fields are already immutable"
            )
    raise error(
        f"{label} has unsupported type {type(value).__name__}; contracts accept "
        "scalars, enums, frozen contracts, sequences, sets, and string-keyed "
        "mappings only"
    )


def freeze_tuple(value: Any, error: Type[Exception], label: str) -> Tuple[Any, ...]:
    """Normalize a sequence field to a frozen tuple.

    Accepts a ``list`` or ``tuple``; rejects a bare ``str`` (iterable, but never
    what a sequence field means), mappings, sets, and other containers so a
    caller mistake is a named error, not a silently reinterpreted value.
    """
    if not isinstance(value, (list, tuple)):
        raise error(
            f"{label} must be a list or tuple, not {type(value).__name__}"
        )
    return freeze(tuple(value), error, label)


def freeze_map(value: Any, error: Type[Exception], label: str) -> FrozenMap:
    """Normalize a mapping field to a deep-frozen `FrozenMap`."""
    if not isinstance(value, Mapping):
        raise error(f"{label} must be a mapping, not {type(value).__name__}")
    return freeze(value, error, label)


def check_real(value: Any, error: Type[Exception], label: str, *,
               optional: bool = True, minimum: Optional[float] = None,
               exclusive_minimum: Optional[float] = None) -> None:
    """Validate a physical scalar: a finite real number (never ``bool``).

    ``None`` passes when *optional*. Bounds are inclusive *minimum* and
    *exclusive_minimum*; both are checked only after finiteness.
    """
    if value is None:
        if optional:
            return
        raise error(f"{label} is required")
    if isinstance(value, bool) or not isinstance(value, Real):
        raise error(f"{label} must be a real number, not {type(value).__name__}")
    if not math.isfinite(value):
        raise error(f"{label} must be finite (got {value!r})")
    if minimum is not None and value < minimum:
        raise error(f"{label} must be >= {minimum} (got {value!r})")
    if exclusive_minimum is not None and value <= exclusive_minimum:
        raise error(f"{label} must be > {exclusive_minimum} (got {value!r})")


def coerce_enum(enum_cls: Type[Enum], value: Any, error: Type[Exception],
                label: str) -> Any:
    """Return *value* as an *enum_cls* member, accepting the member or its
    exact token string; ``None`` passes through. Unknown tokens raise *error*."""
    if value is None or isinstance(value, enum_cls):
        return value
    if isinstance(value, str):
        try:
            return enum_cls(value)
        except ValueError:
            pass
    tokens = ", ".join(repr(m.value) for m in enum_cls)
    raise error(f"{label} must be one of {tokens} (got {value!r})")


def _set(obj: Any, name: str, value: Any) -> None:
    """Assign a normalized value on a frozen dataclass during ``__post_init__``."""
    object.__setattr__(obj, name, value)


# ---------------------------------------------------------------------------
# Selection vocabulary
# ---------------------------------------------------------------------------


class PairRule(str, Enum):
    """How pad pairs are chosen for one net (schema ``nets.<name>.pairs``).

    Values are the exact schema/JSON tokens so a persisted v0.13 selection
    maps straight onto this enum. ``str`` mixin keeps the member usable
    wherever the raw token string is expected without an explicit ``.value``.
    The file-level ``options.pairs`` default admits every rule except
    ``EXPLICIT`` (which needs a per-net pair list).
    """

    ALL = "all"
    FROM_SOURCE = "from-source"
    FIRST_TWO = "first-two"
    EXPLICIT = "explicit"


class ZoneModel(str, Enum):
    """Copper-pour model (schema ``options.zone_model`` and the per-pair
    ``pair_overrides.<pair>.zone_model``)."""

    NONE = "none"
    LADDER = "ladder"
    MESH = "mesh"


@dataclass(frozen=True)
class PairRef:
    """One ordered source→sink pad pair, by stable ``REF.PAD`` name.

    ``"Z1.SDA>Z2.SDA"`` parses to ``PairRef("Z1.SDA", "Z2.SDA")``. The pair is
    directed: the source is the terminal a current/voltage is applied at, the
    sink the terminal measured against, matching v0.13's ``a>b`` ordering.
    """

    source: str
    sink: str

    def __post_init__(self) -> None:
        for label, value in (("source", self.source), ("sink", self.sink)):
            if not isinstance(value, str) or not value.strip():
                raise SelectionError(f"pair {label} must be a non-empty terminal name")
            if ">" in value:
                raise SelectionError(
                    f"pair {label} {value!r} must not contain '>' "
                    "(the pair separator)"
                )

    @classmethod
    def parse(cls, text: str) -> "PairRef":
        """Parse ``"SOURCE>SINK"`` into a `PairRef` (schema pattern
        ``^[^>]+>[^>]+$``)."""
        if not isinstance(text, str) or text.count(">") != 1:
            raise SelectionError(
                f"pair {text!r} must be written as 'SOURCE>SINK' with exactly "
                "one '>'"
            )
        source, sink = text.split(">")
        return cls(source.strip(), sink.strip())

    def reversed(self) -> "PairRef":
        """The same pair written sink-first."""
        return PairRef(self.sink, self.source)

    def __str__(self) -> str:
        return f"{self.source}>{self.sink}"


@dataclass(frozen=True)
class OperatingOverride:
    """Per-pair operating overrides (schema ``nets.<net>.pair_overrides.<pair>``).

    These sit at `OverrideLevel.PAIR_OVERRIDE` (S7.4). Each field is optional;
    ``None`` means "not overridden here — fall back to the operating default"
    (v0.13: ``po.get("current_a", opts["current_a"])`` etc.). The distinction
    between *absent* and *set to the default value* is preserved because v0.13
    reports the overridden key set (``"overridden": sorted(po)``).

    - ``voltage_v`` — source voltage for this pair, V (any finite sign; the
      schema places no bound on it).
    - ``current_a`` — test current for this pair, A, ``>= 0``.
    - ``zone_model`` — pour model for this pair.
    - ``mesh_pitch_mm`` — mesh pitch for this pair, mm, ``> 0``.
    """

    voltage_v: Optional[float] = None
    current_a: Optional[float] = None
    zone_model: Optional[ZoneModel] = None
    mesh_pitch_mm: Optional[float] = None

    def __post_init__(self) -> None:
        check_real(self.voltage_v, SelectionError, "voltage_v")
        check_real(self.current_a, SelectionError, "current_a", minimum=0.0)
        check_real(self.mesh_pitch_mm, SelectionError, "mesh_pitch_mm",
                   exclusive_minimum=0.0)
        _set(self, "zone_model",
             coerce_enum(ZoneModel, self.zone_model, SelectionError, "zone_model"))

    @property
    def overridden(self) -> Tuple[str, ...]:
        """Sorted names of the fields this override actually sets (v0.13's
        ``"overridden"`` report key)."""
        return tuple(sorted(f.name for f in dataclasses.fields(self)
                            if getattr(self, f.name) is not None))

    @property
    def is_empty(self) -> bool:
        return not self.overridden


@dataclass(frozen=True)
class NetSelection:
    """The selection rule and pair overrides for one net (schema ``nets.<net>``).

    Every schema-valid ``nets.<net>`` object is representable, so a v0.13 file
    imports without loss:

    - ``pairs`` is ``None`` when the file omits it; the net then inherits the
      profile's ``default_pair_rule`` (see `SelectionModel.rule_for`).
    - ``source`` is ``""`` when omitted. With ``FROM_SOURCE`` and no source,
      v0.13 uses the net's first terminal — a board-dependent resolution that
      belongs to the analysis layer, so it is not rejected here.
    - ``source`` and ``explicit_pairs`` are retained whatever the rule; they
      are consulted only by ``FROM_SOURCE`` / ``EXPLICIT`` respectively, as in
      v0.13. ``EXPLICIT`` with an empty list is legal (it selects no pairs).
    - ``pair_overrides`` maps the verbatim ``"A>B"`` key to an
      `OperatingOverride`. Keys are kept verbatim (the schema does not
      constrain them, and v0.13 matches them as exact strings); lookup follows
      v0.13 (forward key, then the reversed key) via `override_for`.
    """

    net_name: str
    pairs: Optional[PairRule] = None
    source: str = ""
    explicit_pairs: Tuple[PairRef, ...] = ()
    pair_overrides: Mapping[str, OperatingOverride] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.net_name, str) or not self.net_name.strip():
            raise SelectionError("net_name must be a non-empty string")
        _set(self, "pairs",
             coerce_enum(PairRule, self.pairs, SelectionError,
                         f"net {self.net_name!r}: pairs"))
        if not isinstance(self.source, str):
            raise SelectionError(
                f"net {self.net_name!r}: source must be a string, not "
                f"{type(self.source).__name__}"
            )
        pairs = freeze_tuple(self.explicit_pairs, SelectionError,
                             f"net {self.net_name!r}: explicit_pairs")
        if not all(isinstance(p, PairRef) for p in pairs):
            raise SelectionError(
                f"net {self.net_name!r}: explicit_pairs must contain PairRef "
                "values"
            )
        _set(self, "explicit_pairs", pairs)
        overrides = freeze_map(self.pair_overrides, SelectionError,
                               f"net {self.net_name!r}: pair_overrides")
        for key, value in overrides.items():
            if not key.strip():
                raise SelectionError(
                    f"net {self.net_name!r}: pair_overrides keys must be "
                    "non-empty 'A>B' strings"
                )
            if not isinstance(value, OperatingOverride):
                raise SelectionError(
                    f"net {self.net_name!r}: pair_overrides[{key!r}] must be an "
                    f"OperatingOverride, not {type(value).__name__}"
                )
        _set(self, "pair_overrides", overrides)

    def override_for(self, pair: PairRef) -> Optional[OperatingOverride]:
        """The `OperatingOverride` for *pair*, matching v0.13's lookup: the
        forward ``"A>B"`` key first, then the reversed ``"B>A"`` key; an empty
        forward entry falls through to the reverse one."""
        fwd = self.pair_overrides.get(str(pair))
        if fwd is not None and not fwd.is_empty:
            return fwd
        rev = self.pair_overrides.get(str(pair.reversed()))
        if rev is not None and not rev.is_empty:
            return rev
        return fwd if fwd is not None else rev


@dataclass(frozen=True)
class SelectionModel:
    """A whole-board selection: net include/ignore globs plus per-net rules.

    ``select`` / ``ignore`` are net-name globs (schema semantics: an empty or
    absent ``select`` means every routed net; ``ignore`` is applied after
    ``select`` so it always wins). ``nets`` carries per-net `NetSelection`
    entries keyed by net name — the net-level selection overrides
    (`OverrideLevel.NET_OVERRIDE`) and, nested in them, the per-pair operating
    overrides (`OverrideLevel.PAIR_OVERRIDE`). A net absent from ``nets`` uses
    the analysis profile's default pair rule.

    The object is immutable so tabs can share one instance without one mutating
    another's view; build a changed selection with a new `SelectionModel`.
    """

    select: Tuple[str, ...] = ()
    ignore: Tuple[str, ...] = ()
    nets: Mapping[str, NetSelection] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for label in ("select", "ignore"):
            patterns = freeze_tuple(getattr(self, label), SelectionError, label)
            for pattern in patterns:
                if not isinstance(pattern, str) or not pattern.strip():
                    raise SelectionError(
                        f"{label} entries must be non-empty net-name globs"
                    )
            _set(self, label, patterns)
        nets = freeze_map(self.nets, SelectionError, "nets")
        for key, net_sel in nets.items():
            if not isinstance(net_sel, NetSelection):
                raise SelectionError(
                    f"nets[{key!r}] must be a NetSelection, not "
                    f"{type(net_sel).__name__}"
                )
            if net_sel.net_name != key:
                raise SelectionError(
                    f"nets[{key!r}] carries net_name {net_sel.net_name!r}; the "
                    "map key and the NetSelection net_name must agree"
                )
        _set(self, "nets", nets)

    def rule_for(self, net_name: str, default: PairRule = PairRule.ALL) -> PairRule:
        """The pair rule in effect for *net_name*: its per-net rule if one is
        set, otherwise *default* (the profile-level rule; v0.13 default
        ``"all"``)."""
        net_sel = self.nets.get(net_name)
        if net_sel is not None and net_sel.pairs is not None:
            return net_sel.pairs
        return default

    def override_for(self, net_name: str,
                     pair: PairRef) -> Optional[OperatingOverride]:
        """The per-pair operating override for *pair* on *net_name*, or
        ``None``."""
        net_sel = self.nets.get(net_name)
        return net_sel.override_for(pair) if net_sel is not None else None
