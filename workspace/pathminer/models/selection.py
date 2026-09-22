# v0.1
"""pathminer.models.selection — the shared selection contract (ARCH-005).

`SelectionModel` is the serialization-neutral vocabulary every layer uses to
describe *what to analyse*: which nets, which to ignore, and which pad pairs on
each net. It is the in-memory currency the GUI Investigation browser, the CLI,
the headless runner, and reports all exchange, replacing per-widget copies of
selection state (ARCH-005 objective).

This module defines the domain objects only. It deliberately performs no JSON
parsing, schema validation, or file I/O — that binding lives in the storage /
schema layer (Session 10, ``schema/pcb_net_selection.schema.json``). The field
names and enumerations here mirror that validated draft-07 schema exactly so a
persisted v0.13 net-selection file round-trips into these objects without loss
(Refactor & Development Plan M2: "Import v0.13 net-selection JSON without
loss").

Terminal identity is the stable ``REF.PAD`` name (project specification S7.1,
S9.4; e.g. ``"U9.5"``, ``"Q3.S"``) — never a net number, coordinate, or UUID.
A pad pair is written source-first as ``"A>B"`` (schema pattern
``^[^>]+>[^>]+$``), matching v0.13's ``"Z1.SDA>Z2.SDA"`` convention.

Layer contract (ARCH-002): imports only the standard library. No Qt, no wx, no
KiCad, no file I/O, no upward pathminer imports.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping, Tuple

__all__ = [
    "SelectionError",
    "PairRule",
    "PairRef",
    "NetSelection",
    "SelectionModel",
]


class SelectionError(ValueError):
    """A selection contract invariant was violated."""


class PairRule(str, Enum):
    """How pad pairs are chosen for one net (schema ``nets.<name>.pairs``).

    Values are the exact schema/JSON tokens so a persisted v0.13 selection
    maps straight onto this enum. ``str`` mixin keeps the member usable
    wherever the raw token string is expected without an explicit ``.value``.
    """

    ALL = "all"
    FROM_SOURCE = "from-source"
    FIRST_TWO = "first-two"
    EXPLICIT = "explicit"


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

    def __str__(self) -> str:
        return f"{self.source}>{self.sink}"


@dataclass(frozen=True)
class NetSelection:
    """The pad-pair rule for one net (schema ``nets.<net-name>``).

    Invariants (mirroring the schema's semantics, enforced here so an
    in-memory selection built by any layer is self-consistent before it is
    ever serialized):

    - ``FROM_SOURCE`` requires a ``source`` terminal.
    - ``EXPLICIT`` requires at least one entry in ``explicit_pairs``.
    - ``source`` / ``explicit_pairs`` are only meaningful for their rule; a
      mismatched combination is rejected rather than silently ignored.
    """

    net_name: str
    pairs: PairRule = PairRule.ALL
    source: str = ""
    explicit_pairs: Tuple[PairRef, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.net_name, str) or not self.net_name.strip():
            raise SelectionError("net_name must be a non-empty string")
        if not isinstance(self.pairs, PairRule):
            raise SelectionError(
                f"pairs must be a PairRule, not {type(self.pairs).__name__}"
            )
        if self.pairs is PairRule.FROM_SOURCE:
            if not self.source.strip():
                raise SelectionError(
                    f"net {self.net_name!r}: 'from-source' requires a source "
                    "terminal"
                )
        elif self.source:
            raise SelectionError(
                f"net {self.net_name!r}: 'source' is only valid with the "
                "'from-source' rule"
            )
        if self.pairs is PairRule.EXPLICIT:
            if not self.explicit_pairs:
                raise SelectionError(
                    f"net {self.net_name!r}: 'explicit' requires at least one "
                    "explicit pair"
                )
        elif self.explicit_pairs:
            raise SelectionError(
                f"net {self.net_name!r}: 'explicit_pairs' is only valid with "
                "the 'explicit' rule"
            )
        if not all(isinstance(p, PairRef) for p in self.explicit_pairs):
            raise SelectionError(
                f"net {self.net_name!r}: explicit_pairs must contain PairRef "
                "values"
            )


@dataclass(frozen=True)
class SelectionModel:
    """A whole-board selection: net include/ignore globs plus per-net rules.

    ``select`` / ``ignore`` are net-name globs (schema semantics: an empty or
    absent ``select`` means every routed net; ``ignore`` is applied after
    ``select`` so it always wins). ``nets`` carries per-net `NetSelection`
    overrides keyed by net name; a net absent from ``nets`` uses the analysis
    profile's default pair rule.

    The object is immutable so tabs can share one instance without one mutating
    another's view; build a changed selection with a new `SelectionModel`.
    """

    select: Tuple[str, ...] = ()
    ignore: Tuple[str, ...] = ()
    nets: Mapping[str, NetSelection] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for label, patterns in (("select", self.select), ("ignore", self.ignore)):
            for pattern in patterns:
                if not isinstance(pattern, str) or not pattern.strip():
                    raise SelectionError(
                        f"{label} entries must be non-empty net-name globs"
                    )
        for key, net_sel in self.nets.items():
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

    def rule_for(self, net_name: str, default: PairRule = PairRule.ALL) -> PairRule:
        """The pair rule in effect for *net_name*: its per-net override if
        present, otherwise *default* (the profile-level rule)."""
        net_sel = self.nets.get(net_name)
        return net_sel.pairs if net_sel is not None else default
