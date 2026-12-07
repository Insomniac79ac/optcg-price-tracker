"""Plans - never performs - the import of exact Japanese Bandai prints.

This module answers one question: *given what the official JP Card List
publishes, and what Atlas already holds, what would have to be created?* It
returns that answer as data. It contains no INSERT, UPDATE or DELETE, calls no
`Session.add`/`flush`/`commit`, and is expected to run inside a read-only
database session (see app.plan_canonical_print_import).

Why a planner exists at all
---------------------------
The exact-print identity went live on 2026-08-22:

    (canonical_card_id, language, release_product_id, official_asset_variant)

Alongside identity the planner carries the four print-specific official
metadata values - rarity, block icon, card name and effect text - which the
complete 2026-08-22 JP corpus proves can materially vary between occurrences
of one card code. Those are descriptive, not identity: a difference in any of
them is reported and never proposes a second print.

Every component of that key is a fact somebody has to establish *before* a row
can be written. Getting one wrong does not fail loudly - it silently creates a
duplicate print, or silently attaches prices to the wrong physical printing.
So the establishing step is separated from the writing step, and this is the
establishing step.

What is authoritative here
--------------------------
The Japanese official Card List, and nothing else. Yuyu-Tei, SNKRDUNK, price
similarity and Atlas's own `treatment` labels are all excluded from physical
print identity by construction: none of them is read by any code path below
that produces an identity component. Source mappings are inspected, but only
to *classify* them for a human (see classify_lineage_less_mappings); a mapping
can never move a planned print's identity.

The two refusals that matter
----------------------------
1. `treatment` is never inferred from `_pN`. Bandai's suffix numbers artworks;
   it does not name a finish. A genuinely new printing is planned with
   treatment NULL, and NULL is a legitimate state for a *verified* print under
   the live schema. The only treatment a plan ever carries is one Atlas
   already recorded on an exact match.
2. A product is never identified by its prose. Coded products are matched on
   `(source_catalogue, official_code)`; uncoded ones are matched only on an
   exact frozen-name match against evidence already accepted into
   `release_products`, and otherwise get a *proposed new* product whose real
   identity is the surrogate id a future write step would assign.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import MultipleResultsFound
from sqlalchemy.orm import Session

from app.models import CanonicalCard, Card, CardPrint, ReleaseProduct, Source, SourceCardMapping
from app.services.official_asset_variant import parse_official_asset_variant
from app.services.official_snapshot import normalize_for_comparison
from app.services.official_cardlist import (
    OfficialCardEntry,
    OfficialSeries,
    product_code_from_display_name,
)

# The only language this catalogue can establish. The JP Card List is the JP
# printing; a print in another language is a different catalogue's evidence.
LANGUAGE = "jp"

# --- outcome vocabulary -----------------------------------------------------
#
# Deliberately four outcomes and a separate set of creations, rather than one
# flat list containing both "create_card_print" and "create_multiple". A flat
# list has to grow a new member for every combination, and "create_multiple"
# hides *which* things - so the caller ends up re-deriving the detail anyway.
# Here the outcome says what a human must do, and `creations` says exactly
# what a write step would have to make. `PlannedPrint.action` still renders
# the flat label for anyone who wants it.

OUTCOME_NO_CHANGE = "no_change"
OUTCOME_CREATE = "create"
OUTCOME_NEEDS_REVIEW = "needs_review"
OUTCOME_CONFLICT = "conflict"

CREATE_RELEASE_PRODUCT = "release_product"
CREATE_CANONICAL_CARD = "canonical_card"
CREATE_CARD_PRINT = "card_print"

# --- flags ------------------------------------------------------------------
# Facts about a plan that a human may need to act on, kept separate from the
# outcome so that several can be true at once.

FLAG_ASSET_CHANGED = "asset_changed"
FLAG_MALFORMED_ASSET = "malformed_asset"
FLAG_ENTRY_ASSET_MISMATCH = "entry_asset_mismatch"
FLAG_UNCODED_PRODUCT = "uncoded_product"
# The uncoded product is one Atlas has NOT established. This, not
# FLAG_UNCODED_PRODUCT, is what blocks: an uncoded product Atlas already
# holds under its exact frozen name has had its identity settled by a
# deliberate, evidenced act (app.services.uncoded_product_evidence), and
# re-refusing it would make that act unable to have any effect.
FLAG_UNCODED_PRODUCT_NOT_ESTABLISHED = "uncoded_product_not_established"
FLAG_NEW_PRODUCT_PROPOSED = "new_product_proposed"
FLAG_MULTIPLE_PRODUCTS = "multiple_products"
FLAG_CANONICAL_CARD_CONFLICT = "canonical_card_conflict"
FLAG_CANONICAL_CARD_PLANNED = "canonical_card_planned"
FLAG_DIGEST_NOT_ESTABLISHED = "artwork_digest_not_established"
FLAG_SIBLING_VARIANTS = "sibling_variants_present"
FLAG_MALFORMED_ENTRY = "malformed_entry"
# The category Bandai publishes is not one of the four card types Atlas holds.
# Blocking: an entry like that goes to needs_review and nothing is written for
# it, so a mistyped or newly invented category is never stored as a card type.
FLAG_UNRECOGNISED_CARD_TYPE = "unrecognised_card_type"
# Bandai publishes rarity per *entry*, not per card: a card reprinted into a
# later set can carry 'SPカード' there while its own set lists it as 'SR'
# (observed 2026-08-22 on OP02-013_p3 in OP-08, OP04-024_p2 in OP-06 and
# OP04-044_p2 in OP-05). Atlas records rarity on the canonical card, so that
# difference is information about a printing - not evidence that the canonical
# card is wrong, and not an identity component. It is surfaced, not blocking.
FLAG_RARITY_DIFFERS_BY_PRINTING = "rarity_differs_by_printing"
# Owner t648u (24 Nov 2026, identity_weakening, docs/agent/DECISIONS.md): when
# a LATER import shows the card's own set publishing a second rarity, and the
# card's current canonical rarity is one of the own-set rarities, the
# importer's existing rule (own set publishes several -> NULL,
# canonical_import_apply) applies to the card: the plan carries a
# canonical_rarity_transition to NULL instead of a conflict. Each print keeps
# its own official_rarity. A current value that is NOT an own-set rarity stays
# a conflict: that is a real disagreement about the card.
FLAG_CANONICAL_RARITY_TRANSITION = "canonical_rarity_transition"
# Bandai also republishes the card NAME per entry. The same card code appears
# with 'モンキー・D・ルフィ' under one product and 'モンキー・Ｄ・ルフィ' under
# another (full-width Latin D), and occasionally with a materially different
# spelling - EB01-056 is 'シャーロット・フランペ' in EB-01 and
# 'シャーロット・フランぺ' in OP-10 (observed 2026-08-24 across the complete
# 2026-08-22 JP corpus: 17 card codes, 16 formatting-only and one material).
#
# CanonicalCard.name_jp is the card's BASELINE name - what the card's own set
# published. A later printing spelling it differently is a fact about that
# printing, carried verbatim on CardPrint.official_name, and it is neither a
# reason to split the card nor a reason to rewrite the canonical row. It is
# surfaced, not blocking. See _canonical_card_conflicts.
FLAG_NAME_DIFFERS_BY_PRINTING = "name_differs_by_printing"

# --- print-specific official metadata ---------------------------------------
#
# The four fields the complete 2026-08-22 JP corpus proves can materially vary
# between occurrences of one card code. They are carried so a later write step
# can store what Bandai publishes for one exact printing; nothing here is
# identity, and none of it can create, merge or split a print.

METADATA_FIELDS = (
    "official_rarity",
    "official_block_icon",
    "official_name",
    "official_effect_text",
)

# Per-field comparison against the print Atlas already holds.
METADATA_NOT_POPULATED = "not_populated"
METADATA_EXACT_MATCH = "exact_match"
METADATA_FORMATTING_ONLY = "formatting_only_difference"
METADATA_MATERIAL = "material_difference"

# The whole-row summary. Missing wins over differing: a row with one NULL
# field has not been populated yet, and calling that "differs" would report a
# disagreement with a value nobody ever wrote.
METADATA_MISSING = "missing_metadata"
METADATA_MATCHES = "metadata_matches"
METADATA_DIFFERS = "metadata_differs"

# --- comparing published metadata against CanonicalCard ----------------------
#
# A different question from the one compare_metadata answers. compare_metadata
# holds two values from the same source and the same language side by side -
# what Atlas stored for a printing against what the catalogue publishes for
# that same occurrence - so a difference there is genuinely a difference.
#
# CanonicalCard is not that. It is Atlas's normalised, language-independent
# card identity, and only some of its columns are language-tagged. Comparing
# a Japanese published value against an untagged canonical column classifies a
# *translation* as a data conflict: OP01-001's JP effect text against an
# English CanonicalCard.effect_text is not a material difference, it is two
# languages. So a pair is compared only where the canonical column represents
# the same language as the print, and is `language_not_comparable` otherwise -
# never formatting_only_difference, never material_difference.
METADATA_LANGUAGE_NOT_COMPARABLE = "language_not_comparable"

# The row summary when no field could be compared at all.
METADATA_NOT_COMPARABLE = "metadata_not_comparable"

# The canonical column that means the same thing as an official_* field, per
# print language. A field absent from this table has no language-matched
# counterpart and is never compared:
#
#   official_rarity       CanonicalCard.rarity is one normalised vocabulary
#                         shared across languages; the JP catalogue publishes
#                         'SPカード' where the canonical row records 'SP'.
#   official_block_icon   CanonicalCard has no block-icon column at all.
#   official_effect_text  CanonicalCard.effect_text carries no language tag
#                         and today holds English.
#
# Only the name columns are language-tagged, so only the name is comparable -
# and the corpus agrees that this is the useful one: the single material name
# difference is EB01-056's hiragana ぺ, a real JP-against-JP disagreement.
CANONICAL_COUNTERPART: dict[str, dict[str, str]] = {
    "official_name": {"jp": "name_jp", "en": "name_en"},
}

# Surfaced, never blocking. A metadata difference is information about a
# printing, not a reason to propose a second one - see _decide, which does not
# consult either of these.
FLAG_METADATA_MISSING = "official_metadata_missing"
FLAG_METADATA_DIFFERS = "official_metadata_differs"

# --- lineage-less source mapping classification ------------------------------

MAPPING_EXACT_CANDIDATE = "exact_candidate"
MAPPING_PROBABLE = "probable"
MAPPING_AMBIGUOUS = "ambiguous"
MAPPING_UNRELATED = "unrelated"

VERIFIED = "verified"
NEEDS_REVIEW = "needs_review"


def original_set_code(card_code: str) -> str | None:
    """Atlas's set code for a card, read out of the card code itself.

    `OP01-001` -> `OP-01`, matching every canonical_cards row present on
    staging (checked 2026-08-22). This is a re-spelling of evidence Bandai
    already supplies in the code, not a lookup and not an invention: the
    letters and digits both come from the code's own prefix.
    """
    code = (card_code or "").strip().upper()
    prefix, _, _ = code.partition("-")
    if not prefix:
        return None
    letters = "".join(c for c in prefix if c.isalpha())
    digits = "".join(c for c in prefix if c.isdigit())
    if not letters or not digits:
        return None
    return f"{letters}-{digits}"


def scope_of(baseline_set: str | None) -> str:
    """What a canonical value was established from, in one sentence.

    Shared by the name and rarity notes so an operator reads the same phrase
    for the same fact, and so a card with no original set never reports one as
    `None`.
    """
    if baseline_set:
        return f"the card's own set ({baseline_set})"
    return "consensus across this card's coded occurrences"


def is_promo_card_code(card_code: str) -> bool:
    """Whether this code names a PROMO - a card with no original set.

    Bandai codes every family as `<LETTERS><DIGITS>-<NUMBER>`, and reads its
    set code back out of that prefix:

        ST-*   Starter Deck      ST01-001  -> ST-01
        EB-*   Extra Booster     EB01-012  -> EB-01
        PRB-*  Premium Booster   PRB01-001 -> PRB-01
        OP-*   Booster Pack      OP01-001  -> OP-01

    A promo's prefix carries letters and NO digits, because there is no set
    number to carry: `P-014`. Across the complete 2026-08-22 JP corpus `P` is
    the only such prefix (251 of 4962 entries; every other family is
    letters+digits), so this recognises a real published shape rather than
    hard-coding one string - a second promo family would be read correctly
    without an edit.

    Deliberately stricter than "original_set_code() returned None": that is
    also true of a malformed code like `NOTACODE`, which is not a promo and
    must not be treated as one. A promo needs all three of a separator, an
    alphabetic-only prefix and a numeric suffix.
    """
    code = (card_code or "").strip().upper()
    prefix, sep, number = code.partition("-")
    if not sep or not prefix or not number:
        return False
    return prefix.isalpha() and number.isdigit()


# The only card types the catalogue is allowed to establish. A fixed list of
# Atlas's own spellings, not a mapping: a category outside it is refused, never
# translated into one of these.
ALLOWED_CARD_TYPES = frozenset({"Character", "Event", "Leader", "Stage"})


def _card_type_from_category(category: str | None) -> str | None:
    """Bandai's shouting category as Atlas spells it: `LEADER` -> `Leader`.

    Capitalisation only. No mapping table, because inventing one would let a
    category Bandai adds tomorrow be silently renamed into an Atlas word.
    """
    value = (category or "").strip()
    return value.title() if value else None


@dataclass(frozen=True)
class ProposedCanonicalCard:
    """The canonical card a write step would create, from Bandai fields only."""

    card_code: str
    name_jp: str
    original_set_code: str | None
    rarity: str | None
    card_type: str | None


@dataclass(frozen=True)
class ProposedReleaseProduct:
    """The product a write step would create.

    There is no `id` and no natural key: identity is the surrogate id assigned
    at write time. `first_seen_name` is the verbatim evidence that would create
    the row and is frozen thereafter.
    """

    source_catalogue: str
    official_code: str | None
    display_name: str
    first_seen_name: str
    source_series_id: str | None
    source_url: str | None


@dataclass(frozen=True)
class OfficialMetadata:
    """What Bandai publishes for one exact occurrence. Pure evidence.

    Read from the Card List entry and nowhere else. Never from CanonicalCard:
    the whole point is to answer "what does Bandai publish for this exact
    printing?", and an answer derived from the canonical row would be a
    restatement of Atlas's own normalisation rather than the source's value.
    """

    official_rarity: str | None
    official_block_icon: str | None
    official_name: str | None
    official_effect_text: str | None

    @classmethod
    def from_entry(cls, entry: OfficialCardEntry) -> "OfficialMetadata":
        return cls(
            official_rarity=_verbatim(entry.rarity),
            official_block_icon=_verbatim(_block_value(entry, "block")),
            # The same occurrence value PlannedPrint.official_card_name
            # already carries; kept under its column name so a write step
            # never has to guess which plan field feeds which column.
            official_name=_verbatim(entry.card_name),
            official_effect_text=_verbatim(_block_value(entry, "text")),
        )


@dataclass(frozen=True)
class MetadataComparison:
    """How a value Atlas holds stands against what the catalogue publishes.

    The planner produces one only when Atlas already holds the exact print,
    comparing that print's stored metadata against the occurrence it came from
    - same source, same language. compare_metadata_to_canonical produces one
    for the other question, against CanonicalCard, where fields whose
    canonical column is a different language are `language_not_comparable`
    rather than differences.

    Either way it is only ever reported. It is not an outcome, it is not a
    flag that blocks, and it can never add a creation - a printing whose
    rarity was republished is still the same printing.
    """

    status: str
    fields: dict[str, str]
    differences: tuple[str, ...]

    @property
    def material_fields(self) -> tuple[str, ...]:
        return tuple(n for n, v in self.fields.items() if v == METADATA_MATERIAL)

    @property
    def formatting_only_fields(self) -> tuple[str, ...]:
        return tuple(n for n, v in self.fields.items() if v == METADATA_FORMATTING_ONLY)

    @property
    def not_comparable_fields(self) -> tuple[str, ...]:
        """Fields no comparison was made for, because the canonical column
        does not represent this print's language. Always empty for a
        print-against-catalogue comparison."""
        return tuple(
            n for n, v in self.fields.items() if v == METADATA_LANGUAGE_NOT_COMPARABLE
        )


def _verbatim(value: str | None) -> str | None:
    """The published value unchanged, with absence spelled None.

    The only thing done to it is refusing to store an empty string, which is
    not a published value - it is a missing one wearing a value's clothes.
    Nothing is stripped, folded, case-changed or corrected; Bandai's typos
    included (see CardPrint.official_name).
    """
    if value is None:
        return None
    return value if value != "" else None


def _block_value(entry: OfficialCardEntry, name: str) -> str | None:
    """One published block's raw value, or None when the block is absent."""
    block = entry.field(name)
    return getattr(block, "value", None) if block is not None else None


def compare_metadata(stored: OfficialMetadata, official: OfficialMetadata) -> MetadataComparison:
    """Per-field comparison, reusing the snapshot layer's own normaliser.

    Each field lands in one of four states: not populated on the Atlas row,
    exactly equal, equal once NFKC-folded and whitespace-collapsed
    (`formatting_only_difference`), or genuinely different
    (`material_difference`). The same rule the corpus analysis uses to say
    that 103 of the 133 varying effect texts differ only in formatting, so
    the planner and the snapshot report cannot drift apart.

    The row summary reports missing ahead of differing: a NULL is not a
    disagreement, it is a value Atlas has not written yet.
    """
    fields: dict[str, str] = {}
    differences: list[str] = []

    for name in METADATA_FIELDS:
        held = getattr(stored, name)
        published = getattr(official, name)
        if held is None:
            fields[name] = METADATA_NOT_POPULATED
            continue
        if held == published:
            fields[name] = METADATA_EXACT_MATCH
            continue
        if normalize_for_comparison(held) == normalize_for_comparison(published):
            fields[name] = METADATA_FORMATTING_ONLY
            differences.append(
                f"{name} differs only in formatting (Atlas {held!r}, catalogue {published!r})"
            )
            continue
        fields[name] = METADATA_MATERIAL
        differences.append(
            f"{name} differs materially (Atlas {held!r}, catalogue {published!r})"
        )

    if METADATA_NOT_POPULATED in fields.values():
        status = METADATA_MISSING
    elif differences:
        status = METADATA_DIFFERS
    else:
        status = METADATA_MATCHES

    return MetadataComparison(
        status=status, fields=fields, differences=tuple(differences)
    )


def compare_metadata_to_canonical(
    metadata: OfficialMetadata, card: CanonicalCard, language: str
) -> MetadataComparison:
    """Published metadata against CanonicalCard, language rule applied.

    Same four states as compare_metadata for anything actually compared, plus
    `language_not_comparable` for every field whose canonical counterpart does
    not represent this print's language (see CANONICAL_COUNTERPART). Text in
    two languages is not a disagreement, and reporting it as one turns every
    translated card in the catalogue into a data conflict nobody can resolve.

    The print-specific value stays valid either way: this decides what may be
    *said* about a pair, never whether the published value is kept. Nothing
    here touches compare_metadata, which holds two same-source, same-language
    values side by side and is unaffected by this rule.
    """
    fields: dict[str, str] = {}
    differences: list[str] = []
    compared = 0

    for name in METADATA_FIELDS:
        counterpart = CANONICAL_COUNTERPART.get(name, {}).get(language.lower())
        if counterpart is None:
            fields[name] = METADATA_LANGUAGE_NOT_COMPARABLE
            continue
        compared += 1
        held = _verbatim(getattr(card, counterpart, None))
        published = getattr(metadata, name)
        if held is None:
            fields[name] = METADATA_NOT_POPULATED
            continue
        if held == published:
            fields[name] = METADATA_EXACT_MATCH
            continue
        if normalize_for_comparison(held) == normalize_for_comparison(published):
            fields[name] = METADATA_FORMATTING_ONLY
            differences.append(
                f"{name} differs only in formatting from {counterpart} "
                f"(Atlas {held!r}, catalogue {published!r})"
            )
            continue
        fields[name] = METADATA_MATERIAL
        differences.append(
            f"{name} differs materially from {counterpart} "
            f"(Atlas {held!r}, catalogue {published!r})"
        )

    if compared == 0:
        status = METADATA_NOT_COMPARABLE
    elif METADATA_NOT_POPULATED in fields.values():
        status = METADATA_MISSING
    elif differences:
        status = METADATA_DIFFERS
    else:
        status = METADATA_MATCHES

    return MetadataComparison(
        status=status, fields=fields, differences=tuple(differences)
    )


@dataclass(frozen=True)
class TransitionPrint:
    """One existing card_prints row on a card with a planned rarity transition,
    as the planner read it, with its effective rarity before and after (owner
    t648u C1/C2; CEO 25 Nov: the per-print before/after list is inside
    plan_sha256). Effective rarity is official_rarity, else the canonical value.
    """

    card_print_id: int
    is_active: bool
    official_rarity: str | None
    effective_rarity_before: str | None
    effective_rarity_after: str | None


@dataclass(frozen=True)
class CanonicalRarityTransition:
    """A planned canonical_cards.rarity -> NULL write (owner t648u). Pure data.

    `own_set_rarities` is every distinct rarity the card's own set publishes
    for this card code across the WHOLE snapshot, sorted; the current value is
    always one of them, or no transition is planned.

    `existing_prints` is every card_prints row on the card at planning time,
    active or not, ordered by id, with its effective rarity before and after.
    It is part of the plan (so of plan_sha256); the applier re-reads the rows
    and refuses the run if they no longer match.
    """

    canonical_card_id: int
    card_code: str
    old_rarity: str
    own_set: str
    own_set_rarities: tuple[str, ...]
    existing_prints: tuple[TransitionPrint, ...] = ()


@dataclass(frozen=True)
class PlannedPrint:
    """One official artwork, resolved against Atlas. Pure data."""

    # -- authority
    source_catalogue: str
    source_series_id: str | None
    source_url: str | None
    entry_id: str

    # -- product as Bandai names it for this entry
    official_product_code: str | None
    official_product_display_name: str | None

    # -- card as Bandai publishes it
    card_code: str
    official_card_name: str
    language: str
    official_image_url: str | None
    official_asset_variant: str | None
    official_artwork_sha256: str | None

    # -- print-specific official metadata, verbatim from this occurrence
    #
    # Descriptive, never identity. A difference in any of these is information
    # about a printing and is reported as such; it never proposes a second
    # print. Read from the catalogue entry only - deriving them from
    # CanonicalCard would answer a different question than the one the
    # columns exist for.
    official_metadata: OfficialMetadata

    # -- Atlas descriptive metadata, never derived from the suffix
    treatment: str | None

    # -- what Atlas already holds
    existing_canonical_card_id: int | None
    existing_release_product_id: int | None
    existing_card_print_id: int | None

    # -- the plan
    outcome: str
    creations: tuple[str, ...]
    verification_status: str
    flags: tuple[str, ...]
    reasons: tuple[str, ...]

    proposed_canonical_card: ProposedCanonicalCard | None = None
    proposed_release_product: ProposedReleaseProduct | None = None
    # Present only when Atlas already holds this exact print: there is nothing
    # to compare a proposed print against. None here is "no comparison was
    # possible", which is not the same as "nothing differs".
    metadata_comparison: MetadataComparison | None = None
    # Present only when this entry is the own-set occurrence that settles a
    # canonical rarity transition (FLAG_CANONICAL_RARITY_TRANSITION).
    canonical_rarity_transition: CanonicalRarityTransition | None = None

    # The four published values, addressable directly as well as through
    # `official_metadata`. They are the values a write step would put in the
    # matching card_prints columns, named identically so no mapping table is
    # needed to connect a plan to a column.
    @property
    def official_rarity(self) -> str | None:
        return self.official_metadata.official_rarity

    @property
    def official_block_icon(self) -> str | None:
        return self.official_metadata.official_block_icon

    @property
    def official_name(self) -> str | None:
        return self.official_metadata.official_name

    @property
    def official_effect_text(self) -> str | None:
        return self.official_metadata.official_effect_text

    @property
    def metadata_status(self) -> str | None:
        """`missing_metadata` / `metadata_matches` / `metadata_differs`.

        None when Atlas holds no print to compare against - a proposed print
        has no stored metadata, and reporting "matches" or "differs" for one
        would be inventing a comparison that did not happen.
        """
        return self.metadata_comparison.status if self.metadata_comparison else None

    @property
    def action(self) -> str:
        """The flat label, for callers that want the small vocabulary."""
        if self.outcome == OUTCOME_CONFLICT:
            return OUTCOME_CONFLICT
        if self.outcome == OUTCOME_NEEDS_REVIEW:
            return NEEDS_REVIEW
        if self.outcome == OUTCOME_NO_CHANGE:
            return OUTCOME_NO_CHANGE
        if len(self.creations) > 1:
            return "create_multiple"
        if self.creations:
            return f"create_{self.creations[0]}"
        return OUTCOME_NO_CHANGE

    def to_dict(self) -> dict:
        document = asdict(self)
        document["action"] = self.action
        # Flattened alongside the nested `official_metadata` so a consumer can
        # read `official_rarity` without knowing the plan's internal shape.
        for name in METADATA_FIELDS:
            document[name] = getattr(self, name)
        document["metadata_status"] = self.metadata_status
        return document


@dataclass(frozen=True)
class ClassifiedMapping:
    """A lineage-less source mapping, judged against a planned print.

    Judgement only. Nothing here attaches, edits or scores a mapping, and the
    classification never feeds back into the print's identity.
    """

    mapping_id: int
    source_name: str | None
    source_card_id: str | None
    source_url: str | None
    legacy_card_code: str | None
    review_status: str
    classification: str
    reason: str


@dataclass
class ImportPlan:
    """Everything one planning run established."""

    prints: list[PlannedPrint] = field(default_factory=list)
    mappings: list[ClassifiedMapping] = field(default_factory=list)
    # Early warning (owner t642u item 5, t648u): every card in the snapshot
    # whose own set publishes several rarities while its canonical rarity is
    # still set, in scope or not. Sorted by card code. Pure data.
    same_set_rarity_differences: list[dict[str, Any]] = field(default_factory=list)

    def by_outcome(self, outcome: str) -> list[PlannedPrint]:
        return [p for p in self.prints if p.outcome == outcome]

    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for planned in self.prints:
            counts[planned.outcome] = counts.get(planned.outcome, 0) + 1
        return counts

    def metadata_coverage(self) -> dict[str, int]:
        """How many planned occurrences carry each published metadata value.

        Coverage of the *catalogue*, not of Atlas: it answers "did Bandai
        publish this for the occurrences in this run?", which is the question
        that decides whether a field could ever be required.
        """
        return {
            name: sum(1 for p in self.prints if getattr(p, name) is not None)
            for name in METADATA_FIELDS
        }

    def metadata_statuses(self) -> dict[str, int]:
        """Metadata comparison outcomes, counted over prints Atlas already holds."""
        statuses: dict[str, int] = {}
        for planned in self.prints:
            status = planned.metadata_status
            if status is not None:
                statuses[status] = statuses.get(status, 0) + 1
        return statuses


# A caller-supplied way to learn an official asset's SHA-256. Injected rather
# than imported so the planner itself never performs I/O: tests pass a dict's
# lookup, the CLI passes a network fetcher, and passing nothing is a supported
# mode that simply cannot establish `artwork_key` evidence.
DigestProvider = Callable[[str], str | None]


class PrintImportPlanner:
    """Resolves official Card List entries against Atlas. Read-only."""

    def __init__(
        self,
        session: Session,
        *,
        source_catalogue: str = "bandai_jp",
        digest_provider: DigestProvider | None = None,
        authorised_uncoded_names: Iterable[str] | None = None,
        own_set_rarities: dict[str, dict[str, frozenset[str]]] | None = None,
    ) -> None:
        self._session = session
        # card code -> product code -> distinct rarities that product publishes
        # for the card, measured over the whole snapshot (see plan_entries).
        # Empty means no transition can be planned, which keeps every caller
        # that does not pass it on the old conflict behaviour (fail closed).
        self._own_set_rarities = own_set_rarities or {}
        # canonical card id -> its prints as read for a planned transition.
        self._transition_prints_cache: dict[int, tuple[TransitionPrint, ...]] = {}
        self._catalogue = source_catalogue
        self._digest_provider = digest_provider
        # Prefetched Atlas state, built once on first use. `None` means "not
        # loaded yet" and is distinct from an empty index, so an Atlas that
        # genuinely holds no products is not re-queried on every entry.
        self._products_by_code: dict[str, list[ReleaseProduct]] | None = None
        self._uncoded_products: list[ReleaseProduct] | None = None
        # Exact frozen names an operator explicitly authorised this run to
        # establish, each already proved by
        # app.services.uncoded_product_evidence. Empty for every caller that
        # does not pass one, which is what keeps the default behaviour - an
        # unestablished uncoded product blocks - completely unchanged.
        self._authorised_uncoded_names = frozenset(authorised_uncoded_names or ())
        self._cards_by_code: dict[str, list[CanonicalCard]] | None = None
        self._prints_by_identity: dict[tuple[int, int, str], list[CardPrint]] | None = None

    # -- prefetch ----------------------------------------------------------
    #
    # Why this exists
    # ---------------
    # The planner is read-only and never writes, so every row it can observe
    # is already present before the first entry is planned and cannot change
    # underneath the run. That makes a one-time read exactly equivalent to
    # re-querying per entry - and re-querying per entry is what made a
    # 4,962-entry corpus issue tens of thousands of round trips, which no
    # SSH tunnel survives.
    #
    # Each index keeps a *list* per key rather than a single row. That is the
    # point: `scalar_one_or_none()` raises on a duplicate, and collapsing the
    # index into one row per key would silently convert that refusal into a
    # first-match answer. `_only` below reproduces the same three outcomes.

    @staticmethod
    def _only(rows: list, describe: str):
        """`scalar_one_or_none()` semantics against a prefetched bucket.

        None for no row, the row for exactly one, and `MultipleResultsFound`
        for more than one - the same exception type, from the same package,
        that the per-entry query raised.
        """
        if not rows:
            return None
        if len(rows) > 1:
            raise MultipleResultsFound(
                f"Multiple rows were found for {describe}"
            )
        return rows[0]

    def _load_products(self) -> None:
        if self._products_by_code is not None:
            return
        # Both halves of the product question - by code, and uncoded by exact
        # name - are answered from this one read, filtered by exactly the
        # catalogue predicate the per-entry queries used.
        rows = (
            self._session.execute(
                select(ReleaseProduct)
                .where(ReleaseProduct.source_catalogue == self._catalogue)
                .order_by(ReleaseProduct.id)
            )
            .scalars()
            .all()
        )
        by_code: dict[str, list[ReleaseProduct]] = {}
        uncoded: list[ReleaseProduct] = []
        for row in rows:
            if row.official_code is None:
                uncoded.append(row)
            else:
                by_code.setdefault(row.official_code, []).append(row)
        self._products_by_code = by_code
        self._uncoded_products = uncoded

    def _load_cards(self) -> None:
        if self._cards_by_code is not None:
            return
        rows = (
            self._session.execute(select(CanonicalCard).order_by(CanonicalCard.id))
            .scalars()
            .all()
        )
        by_code: dict[str, list[CanonicalCard]] = {}
        for row in rows:
            by_code.setdefault(row.card_code, []).append(row)
        self._cards_by_code = by_code

    def _load_prints(self) -> None:
        if self._prints_by_identity is not None:
            return
        # Keyed on exactly the four identity columns the per-entry query
        # filtered on - never treatment, never artwork_key, never
        # release_product_code, never card code alone. `language` and
        # `is_active` are pushed into the WHERE clause exactly as before, so
        # the index cannot answer for an inactive or non-JP print.
        rows = (
            self._session.execute(
                select(CardPrint)
                .where(
                    CardPrint.language == LANGUAGE,
                    CardPrint.is_active.is_(True),
                )
                .order_by(CardPrint.id)
            )
            .scalars()
            .all()
        )
        index: dict[tuple[int, int, str], list[CardPrint]] = {}
        for row in rows:
            if row.canonical_card_id is None or row.release_product_id is None:
                # Cannot satisfy the identity predicate, which compares both
                # columns to concrete ids; NULL would never have matched.
                continue
            key = (row.canonical_card_id, row.release_product_id, row.official_asset_variant)
            index.setdefault(key, []).append(row)
        self._prints_by_identity = index

    # -- lookups (all SELECT) ---------------------------------------------
    def same_set_rarity_differences(self) -> list[dict[str, Any]]:
        """Cards whose own set publishes 2+ rarities while canonical rarity is set.

        Read from the own-set rarities this planner was given (the whole
        snapshot) and Atlas's canonical rows. A card code with no single
        canonical row is left out (nothing to compare). Report only: this
        changes no plan outcome.
        """
        self._load_cards()
        assert self._cards_by_code is not None
        rows: list[dict[str, Any]] = []
        for card_code in sorted(self._own_set_rarities):
            cards = self._cards_by_code.get(card_code, [])
            if len(cards) != 1:
                continue
            card = cards[0]
            current = (card.rarity or "").strip()
            if not current:
                continue
            own_set = self._baseline_set_code(card)
            seen = self._own_set_rarities[card_code].get(own_set) if own_set else None
            distinct = sorted({r.strip() for r in (seen or ()) if r and r.strip()})
            if len(distinct) < 2:
                continue
            rows.append(
                {
                    "card_code": card.card_code,
                    "canonical_card_id": card.id,
                    "canonical_rarity": current,
                    "own_set": own_set,
                    "own_set_rarities": distinct,
                }
            )
        return rows

    def _transition_prints(self, card: CanonicalCard) -> tuple[TransitionPrint, ...]:
        """Every card_prints row on `card`, active or not, any language, by id
        (the same rows the applier's C1/C2 preflight reads). SELECT only."""
        cache = self._transition_prints_cache
        if card.id in cache:
            return cache[card.id]
        canonical = (card.rarity or "").strip() or None
        rows = (
            self._session.execute(
                select(CardPrint)
                .where(CardPrint.canonical_card_id == card.id)
                .order_by(CardPrint.id)
            )
            .scalars()
            .all()
        )
        result = []
        for cp in rows:
            own = (cp.official_rarity or "").strip() or None
            result.append(
                TransitionPrint(
                    card_print_id=cp.id,
                    is_active=bool(cp.is_active),
                    official_rarity=cp.official_rarity,
                    effective_rarity_before=own or canonical,
                    effective_rarity_after=own,
                )
            )
        cache[card.id] = tuple(result)
        return cache[card.id]

    def _canonical_card(self, card_code: str) -> CanonicalCard | None:
        self._load_cards()
        assert self._cards_by_code is not None
        return self._only(
            self._cards_by_code.get(card_code, []),
            f"canonical card with card_code {card_code!r}",
        )

    def _product_by_code(self, official_code: str) -> ReleaseProduct | None:
        self._load_products()
        assert self._products_by_code is not None
        return self._only(
            self._products_by_code.get(official_code, []),
            f"{self._catalogue} release product with official code {official_code!r}",
        )

    def _uncoded_product_by_exact_name(self, name: str) -> ReleaseProduct | None:
        """An uncoded product already established under this exact name.

        Exact, untransformed comparison against the frozen evidence fields. No
        casefolding, no whitespace-insensitive matching, no similarity: the
        repo's own normalize_release_text collapses 30 Bandai products into 13
        keys, so anything fuzzier than equality would merge real products.
        """
        self._load_products()
        assert self._uncoded_products is not None
        # First match wins, exactly as before. This lookup was never
        # `scalar_one_or_none`, so it is deliberately NOT routed through
        # `_only`: two uncoded products sharing a name was always resolved,
        # never refused.
        for candidate in self._uncoded_products:
            if name in (candidate.first_seen_name, candidate.display_name):
                return candidate
        return None

    def _exact_print(
        self, canonical_card_id: int, release_product_id: int, variant: str
    ) -> CardPrint | None:
        """The one print holding this exact identity, if Atlas has it.

        Exactly the four identity columns - never treatment, never
        artwork_key, never release_product_code, never card code alone.
        """
        self._load_prints()
        assert self._prints_by_identity is not None
        return self._only(
            self._prints_by_identity.get((canonical_card_id, release_product_id, variant), []),
            f"active {LANGUAGE} card print with canonical_card_id={canonical_card_id}, "
            f"release_product_id={release_product_id}, official_asset_variant={variant!r}",
        )

    # -- planning ----------------------------------------------------------
    def plan_entry(
        self,
        entry: OfficialCardEntry,
        *,
        series_index: Sequence[OfficialSeries] = (),
        sibling_count: int = 1,
    ) -> PlannedPrint:
        """Resolve one official Card List entry into a plan."""
        flags: list[str] = []
        reasons: list[str] = []
        creations: list[str] = []

        card_code = (entry.card_code or "").strip()
        variant = parse_official_asset_variant(entry.image_url, card_code)
        # What Bandai publishes for this occurrence, read straight off the
        # entry. Established before anything is resolved against Atlas so it
        # cannot be contaminated by what Atlas already holds.
        official_metadata = OfficialMetadata.from_entry(entry)

        if not entry.is_wellformed:
            flags.append(FLAG_MALFORMED_ENTRY)
            reasons.append(
                "the catalogue entry is missing one of entry id, card code or card name, "
                "so it cannot establish identity"
            )

        if _card_type_from_category(entry.category) not in ALLOWED_CARD_TYPES:
            flags.append(FLAG_UNRECOGNISED_CARD_TYPE)
            reasons.append(
                f"the catalogue category {entry.category!r} is not one of "
                f"{', '.join(sorted(ALLOWED_CARD_TYPES))}, so no card type is established "
                "from it and nothing is written for this entry"
            )

        # --- official artwork variant, from the asset address only ---------
        if variant is None:
            flags.append(FLAG_MALFORMED_ASSET)
            reasons.append(
                f"the official asset address {entry.image_url!r} does not resolve to an "
                f"artwork variant for card code {card_code!r}"
            )
        else:
            # The entry id is Bandai's own name for this artwork. If it and the
            # asset disagree, one of them is not this printing's evidence.
            expected_entry_suffix = "" if variant == "base" else f"_{variant}"
            expected_entry_id = f"{card_code}{expected_entry_suffix}"
            if entry.entry_id and entry.entry_id.upper() != expected_entry_id.upper():
                flags.append(FLAG_ENTRY_ASSET_MISMATCH)
                reasons.append(
                    f"catalogue entry id {entry.entry_id!r} does not agree with the artwork "
                    f"variant {variant!r} parsed from the asset address"
                )

        if sibling_count > 1:
            flags.append(FLAG_SIBLING_VARIANTS)
            reasons.append(
                f"Bandai publishes {sibling_count} official artworks for {card_code}; this "
                "plan describes exactly one of them"
            )

        # --- product -------------------------------------------------------
        product_name: str | None = None
        product_code: str | None = None
        existing_product: ReleaseProduct | None = None
        proposed_product: ProposedReleaseProduct | None = None

        if len(entry.product_names) > 1:
            flags.append(FLAG_MULTIPLE_PRODUCTS)
            reasons.append(
                "the entry names more than one product "
                f"({', '.join(entry.product_names)}), so one product identity cannot be "
                "established for a single print"
            )
        if entry.product_names:
            product_name = entry.product_names[0]
            product_code = product_code_from_display_name(product_name)

        series_for_code = None
        if product_code:
            series_for_code = next(
                (s for s in series_index if s.official_code == product_code), None
            )
            existing_product = self._product_by_code(product_code)
            if existing_product is None:
                creations.append(CREATE_RELEASE_PRODUCT)
                flags.append(FLAG_NEW_PRODUCT_PROPOSED)
                # Prefer the series picker's own full title: it is the
                # catalogue's authoritative name for the product, where the
                # entry's 入手情報 line is an abbreviated rendering of it.
                authoritative_name = (
                    series_for_code.display_name if series_for_code else product_name
                )
                proposed_product = ProposedReleaseProduct(
                    source_catalogue=self._catalogue,
                    official_code=product_code,
                    display_name=authoritative_name or product_name or "",
                    first_seen_name=authoritative_name or product_name or "",
                    source_series_id=series_for_code.series_id if series_for_code else None,
                    source_url=series_for_code.source_url if series_for_code else None,
                )
                reasons.append(
                    f"Atlas has no {self._catalogue} product with official code "
                    f"{product_code!r}; creation is proposed from catalogue evidence"
                )
        elif product_name:
            flags.append(FLAG_UNCODED_PRODUCT)
            existing_product = self._uncoded_product_by_exact_name(product_name)
            if existing_product is not None:
                reasons.append(
                    f"reusing the established uncoded product #{existing_product.id} matched "
                    "on its exact frozen catalogue name"
                )
            else:
                creations.append(CREATE_RELEASE_PRODUCT)
                flags.append(FLAG_NEW_PRODUCT_PROPOSED)
                if product_name not in self._authorised_uncoded_names:
                    flags.append(FLAG_UNCODED_PRODUCT_NOT_ESTABLISHED)
                else:
                    reasons.append(
                        f"the uncoded product {product_name!r} is not established, and this "
                        "run was explicitly authorised to establish it from proved frozen "
                        "catalogue evidence"
                    )
                proposed_product = ProposedReleaseProduct(
                    source_catalogue=self._catalogue,
                    official_code=None,
                    display_name=product_name,
                    first_seen_name=product_name,
                    source_series_id=None,
                    source_url=None,
                )
                reasons.append(
                    f"the product {product_name!r} carries no official code, and no existing "
                    "uncoded product matches it exactly; a new product with surrogate identity "
                    "is proposed rather than merging on a similar name"
                )
        else:
            reasons.append("the entry names no product, so product identity cannot be established")

        # --- canonical card --------------------------------------------------
        existing_card = self._canonical_card(card_code) if card_code else None
        proposed_card: ProposedCanonicalCard | None = None
        conflict = False
        rarity_transition: CanonicalRarityTransition | None = None

        if existing_card is not None:
            baseline_for_card = self._baseline_set_code(existing_card)
            own_set_seen = (
                self._own_set_rarities.get(card_code.strip().upper(), {}).get(baseline_for_card)
                if baseline_for_card
                else None
            )
            differences, notes = self._canonical_card_conflicts(
                existing_card, entry, product_code, own_set_rarities=own_set_seen
            )
            if not differences and any(f == FLAG_CANONICAL_RARITY_TRANSITION for f, _ in notes):
                rarity_transition = CanonicalRarityTransition(
                    canonical_card_id=existing_card.id,
                    card_code=existing_card.card_code,
                    old_rarity=existing_card.rarity,
                    own_set=baseline_for_card,
                    own_set_rarities=tuple(sorted(own_set_seen or ())),
                    existing_prints=self._transition_prints(existing_card),
                )
            for note_flag, note in notes:
                flags.append(note_flag)
                reasons.append(note)
            if differences:
                conflict = True
                flags.append(FLAG_CANONICAL_CARD_CONFLICT)
                reasons.append(
                    "existing canonical card #%d disagrees with the catalogue on %s"
                    % (existing_card.id, "; ".join(differences))
                )
        elif card_code:
            creations.append(CREATE_CANONICAL_CARD)
            flags.append(FLAG_CANONICAL_CARD_PLANNED)
            proposed_card = ProposedCanonicalCard(
                card_code=card_code,
                name_jp=entry.card_name,
                original_set_code=original_set_code(card_code),
                rarity=(entry.rarity or "").strip() or None,
                card_type=_card_type_from_category(entry.category),
            )
            reasons.append(
                f"Atlas has no canonical card for {card_code}; the catalogue proves it exists, "
                "so creation is proposed from Bandai fields only"
            )

        # --- the exact print --------------------------------------------------
        existing_print: CardPrint | None = None
        if existing_card is not None and existing_product is not None and variant is not None:
            existing_print = self._exact_print(existing_card.id, existing_product.id, variant)

        digest = self._digest(entry.image_url)

        treatment: str | None = None
        metadata_comparison: MetadataComparison | None = None
        if existing_print is not None:
            # The only treatment a plan ever carries: one Atlas already holds.
            treatment = existing_print.treatment
            reasons.append(
                f"exact identity already held by card_print #{existing_print.id} "
                f"(canonical_card={existing_card.id}, language={LANGUAGE}, "
                f"release_product={existing_product.id}, variant={variant})"
            )
            if digest and existing_print.artwork_key and digest != existing_print.artwork_key:
                flags.append(FLAG_ASSET_CHANGED)
                reasons.append(
                    "the official asset digest no longer equals this print's artwork_key "
                    f"(catalogue {digest[:12]}..., Atlas {existing_print.artwork_key[:12]}...); "
                    "this is the same exact print, so no duplicate is proposed"
                )
            # Metadata is compared only against a print that already exists,
            # and only ever reported. It is deliberately computed after the
            # identity decision above, and feeds nothing back into it: the
            # outcome below stays no_change and `creations` stays empty no
            # matter what this finds.
            metadata_comparison = compare_metadata(
                OfficialMetadata(
                    official_rarity=existing_print.official_rarity,
                    official_block_icon=existing_print.official_block_icon,
                    official_name=existing_print.official_name,
                    official_effect_text=existing_print.official_effect_text,
                ),
                official_metadata,
            )
            if metadata_comparison.status == METADATA_MISSING:
                flags.append(FLAG_METADATA_MISSING)
                unpopulated = [
                    name
                    for name, state in metadata_comparison.fields.items()
                    if state == METADATA_NOT_POPULATED
                ]
                reasons.append(
                    "card_print #%d carries no authoritative print-specific metadata for %s; "
                    "the catalogue publishes it, but nothing is written here"
                    % (existing_print.id, ", ".join(unpopulated))
                )
            elif metadata_comparison.status == METADATA_DIFFERS:
                flags.append(FLAG_METADATA_DIFFERS)
                reasons.append(
                    "the catalogue disagrees with card_print #%d on %s; this is the same "
                    "exact print, so no duplicate is proposed"
                    % (existing_print.id, "; ".join(metadata_comparison.differences))
                )
        else:
            creations.append(CREATE_CARD_PRINT)
            reasons.append(
                "no active print holds this exact identity "
                "(canonical_card, language, release_product, official_asset_variant)"
            )
            if digest is None:
                flags.append(FLAG_DIGEST_NOT_ESTABLISHED)
                reasons.append(
                    "no SHA-256 was established for the official asset, so the artwork_key "
                    "evidence a verified print requires is missing"
                )

        # --- outcome ----------------------------------------------------------
        outcome, verification_status = self._decide(
            conflict=conflict,
            flags=flags,
            creations=creations,
            existing_print=existing_print,
            variant=variant,
            product_resolved=existing_product is not None or proposed_product is not None,
        )

        return PlannedPrint(
            source_catalogue=self._catalogue,
            # Series provenance is only known when the entry's product code
            # appears in the catalogue's own series picker. An uncoded product
            # has no series page, so None is the truthful answer.
            source_series_id=series_for_code.series_id if series_for_code else None,
            source_url=series_for_code.source_url if series_for_code else None,
            entry_id=entry.entry_id,
            official_product_code=product_code,
            official_product_display_name=(
                series_for_code.display_name if series_for_code else product_name
            ),
            card_code=card_code,
            official_card_name=entry.card_name,
            language=LANGUAGE,
            official_image_url=entry.image_url,
            official_asset_variant=variant,
            official_artwork_sha256=digest,
            official_metadata=official_metadata,
            treatment=treatment,
            existing_canonical_card_id=existing_card.id if existing_card else None,
            existing_release_product_id=existing_product.id if existing_product else None,
            existing_card_print_id=existing_print.id if existing_print else None,
            outcome=outcome,
            creations=tuple(dict.fromkeys(creations)),
            verification_status=verification_status,
            flags=tuple(dict.fromkeys(flags)),
            reasons=tuple(reasons),
            proposed_canonical_card=proposed_card,
            proposed_release_product=proposed_product,
            metadata_comparison=metadata_comparison,
            canonical_rarity_transition=rarity_transition,
        )

    @staticmethod
    def _baseline_set_code(card: CanonicalCard) -> str | None:
        """The set code whose printing established this canonical row, upper-cased.

        Atlas's own column is the authority; the code is only derived from the
        card code when the column is NULL, so a card whose recorded original
        set disagrees with its code is compared against what Atlas actually
        recorded rather than against a guess.
        """
        recorded = (card.original_set_code or "").strip().upper()
        if recorded:
            return recorded
        derived = original_set_code(card.card_code or "")
        return derived.upper() if derived else None

    @classmethod
    def _is_baseline_occurrence(
        cls, card: CanonicalCard, product_code: str | None
    ) -> bool:
        """Whether this entry IS the card's own-set printing.

        An uncoded product (`product_code is None`) is never the baseline: the
        card's own set has a code by definition.
        """
        baseline = cls._baseline_set_code(card)
        code = (product_code or "").strip().upper()
        return bool(baseline and code and code == baseline)

    @classmethod
    def _canonical_card_conflicts(
        cls,
        card: CanonicalCard,
        entry: OfficialCardEntry,
        product_code: str | None,
        *,
        own_set_rarities: frozenset[str] | None = None,
    ) -> tuple[list[str], list[tuple[str, str]]]:
        """Material identity disagreements, and print-scoped differences.

        Returns `(conflicts, notes)`, where each note is `(flag, reason)` so
        the caller attaches the flag that actually describes it rather than
        one blanket flag for every kind of note. Only fields Bandai actually
        publishes are compared, and only when Atlas holds a value: a NULL in
        Atlas is missing information the catalogue can fill, not a
        contradiction of it.

        BASELINE-SCOPED COMPARISON. Two of the three fields are published per
        ENTRY, not per card, so which occurrence they are compared against is
        the whole question. A canonical row is established from the card's own
        set - the occurrence whose product code equals the card code's set
        code - so that occurrence is the one `name_jp` and `rarity` are
        answerable against. A later printing that spells the name or lists the
        rarity differently is describing itself, and comparing it to the
        canonical row would report a disagreement that does not exist and
        invite someone to "fix" a canonical card that is already right.

        The name case is the one this rule was added for. Across the complete
        2026-08-22 JP corpus, 17 card codes carry more than one published
        spelling: 16 differ only by NFKC-foldable formatting (full-width 'Ｄ'
        for 'D', '＆' for '&') and EB01-056 differs materially
        ('シャーロット・フランペ' in EB-01, 'シャーロット・フランぺ' in
        OP-10). Every one of them is a NON-baseline occurrence. Neither kind
        may change print identity, create a second canonical card, or rewrite
        `name_jp`; the exact published spelling is already preserved on
        `CardPrint.official_name` for that printing, so nothing is lost by
        recording the difference instead of blocking on it. Whether a
        difference is formatting-only or material is reported, because
        "Bandai fixed a typo" and "Bandai used a different character" are
        different facts about the same printing - but both are descriptive.

        `card_type` is NOT baseline-scoped. It describes the card rather than
        the printing, so a difference anywhere is a real disagreement.

        WHEN NO BASELINE CAN LEGITIMATELY EXIST - a promo, whose code carries
        no set number and whose `original_set_code` is therefore NULL (see
        migration d1c48b7f36ae) - there is no own-set occurrence to scope the
        comparison to, and there never will be. The canonical name for such a
        card is established by CONSENSUS over its coded occurrences
        (canonical_import_apply.resolve_canonical_baseline), so what is
        compared here is each occurrence against that established consensus:

            exact                -> nothing to report
            formatting-only      -> descriptive name_differs_by_printing note
            material             -> canonical-card conflict

        That is deliberately stricter than the has-a-baseline case above,
        where a material difference on a LATER printing is still only
        descriptive because the baseline settles the canonical name. Here
        nothing settles it, so a materially different spelling is a real
        disagreement about what the card is called and must block. What must
        NOT happen is the reverse of a baseline rule - treating every
        occurrence as authoritative, so that any difference at all conflicts.
        P-075 is the case that proves it: its two coded PRB-02 occurrences
        agree on 'モンキー・Ｄ・ルフィ' while its two uncoded occurrences publish
        'モンキー・D・ルフィ', a formatting-only difference that must stay a
        note if those uncoded products are ever resolved.

        No occurrence is ever picked to settle a tie - not the first, not the
        most common, not the earliest or latest.
        """
        conflicts: list[str] = []
        notes: list[tuple[str, str]] = []
        # Resolved ONCE, and shared by both baseline-scoped rules below.
        baseline_set = cls._baseline_set_code(card)
        is_baseline = cls._is_baseline_occurrence(card, product_code)

        catalogue_name = (entry.card_name or "").strip()
        if card.name_jp and catalogue_name and card.name_jp.strip() != catalogue_name:
            formatting_only = normalize_for_comparison(
                card.name_jp
            ) == normalize_for_comparison(catalogue_name)
            if is_baseline:
                # The card's own set disagreeing with the canonical row is a
                # real disagreement about the card, not about a printing.
                conflicts.append(f"name_jp ({card.name_jp!r} vs {catalogue_name!r})")
            elif baseline_set is None and not formatting_only:
                # No baseline can ever exist for this card, so nothing settles
                # the canonical spelling and a materially different one is a
                # genuine disagreement. Formatting-only falls through to a note.
                conflicts.append(
                    f"name_jp ({card.name_jp!r} vs {catalogue_name!r}); this card has no "
                    "original set, so no occurrence can settle the canonical name"
                )
            else:
                notes.append(
                    (
                        FLAG_NAME_DIFFERS_BY_PRINTING,
                        f"the catalogue publishes this printing's name as {catalogue_name!r} "
                        f"while canonical card #{card.id} records {card.name_jp!r} from "
                        f"{scope_of(baseline_set)}; the difference is "
                        + ("formatting-only" if formatting_only else "material")
                        + " and is a property of this printing, preserved verbatim on the "
                        "print's official_name - it is not a canonical-card disagreement",
                    )
                )

        catalogue_rarity = (entry.rarity or "").strip()
        if card.rarity and catalogue_rarity and card.rarity.strip().upper() != catalogue_rarity.upper():
            # `is_baseline`, not a second reading of the column. The two
            # baseline-scoped rules in this method MUST agree about which
            # occurrence is authoritative, and resolving the baseline twice by
            # different means is how they would drift apart: the helper falls
            # back to deriving the set code from the card code, so a card whose
            # column is NULL but whose code is readable is a baseline to one
            # rule and not to the other. Since d1c48b7f36ae made the column
            # nullable that state is representable, so it is resolved once.
            current = card.rarity.strip().upper()
            seen = {r.strip().upper() for r in (own_set_rarities or ()) if r and r.strip()}
            if is_baseline and len(seen) >= 2 and current in seen:
                # Owner t648u: the own set now publishes several rarities and
                # the current value is one of them, so the importer's own rule
                # (several -> NULL) applies to the card. A transition, not a
                # conflict; the applier re-checks every print first (C1, C2).
                notes.append(
                    (
                        FLAG_CANONICAL_RARITY_TRANSITION,
                        f"the card's own set ({baseline_set}) now publishes "
                        f"{len(seen)} rarities for this card ({', '.join(sorted(seen))}); "
                        f"canonical card #{card.id} records {card.rarity!r}, one of them, "
                        "so its canonical rarity is planned to become NULL as the "
                        "importer's rule says; each print keeps its own official_rarity",
                    )
                )
            elif is_baseline:
                conflicts.append(f"rarity ({card.rarity!r} vs {catalogue_rarity!r})")
            else:
                notes.append(
                    (
                        FLAG_RARITY_DIFFERS_BY_PRINTING,
                        f"the catalogue lists this printing's rarity as {catalogue_rarity!r} "
                        f"while canonical card #{card.id} records {card.rarity!r} for "
                        f"{scope_of(baseline_set)}; Bandai publishes rarity per printing, so "
                        "this is a property of this printing and not a canonical-card "
                        "disagreement",
                    )
                )

        catalogue_type = _card_type_from_category(entry.category)
        # A category that is not a card type is refused on its own (FLAG_UNRECOGNISED_CARD_TYPE,
        # needs_review for this entry only). Comparing it with the stored type would turn
        # that into a conflict, and one conflict aborts the whole apply run.
        if (
            catalogue_type in ALLOWED_CARD_TYPES
            and card.card_type
            and card.card_type.strip().lower() != catalogue_type.lower()
        ):
            conflicts.append(f"card_type ({card.card_type!r} vs {catalogue_type!r})")
        return conflicts, notes

    @staticmethod
    def _decide(
        *,
        conflict: bool,
        flags: Sequence[str],
        creations: Sequence[str],
        existing_print: CardPrint | None,
        variant: str | None,
        product_resolved: bool,
    ) -> tuple[str, str]:
        """The single place an outcome and a verification status are chosen.

        The standard is not relaxed to increase coverage: every ambiguity in
        an identity component lands in needs_review, including ones that would
        be tempting to wave through (an uncoded product, a changed asset, a
        catalogue entry naming two products).
        """
        if conflict:
            return OUTCOME_CONFLICT, NEEDS_REVIEW

        blocking = {
            FLAG_MALFORMED_ENTRY,
            FLAG_UNRECOGNISED_CARD_TYPE,
            FLAG_MALFORMED_ASSET,
            FLAG_ENTRY_ASSET_MISMATCH,
            FLAG_MULTIPLE_PRODUCTS,
            FLAG_DIGEST_NOT_ESTABLISHED,
            FLAG_ASSET_CHANGED,
            # An uncoded product that Atlas has not already established cannot
            # be told apart from a product it already holds under another
            # spelling, so a human decides before anything is created.
            #
            # Narrowed on 2026-08-30 from FLAG_UNCODED_PRODUCT to
            # FLAG_UNCODED_PRODUCT_NOT_ESTABLISHED, which is what that
            # sentence always described. The broader flag is raised for every
            # uncoded entry including ones whose product Atlas HAS
            # established, so blocking on it made establishing a product
            # unable to change any outcome - while
            # canonical_import_apply.evaluate_eligibility already documented
            # the opposite ("an uncoded product that is not already
            # established never reaches here") and has a test asserting an
            # established one is not refused. The two layers disagreed; this
            # is the planner adopting the rule the apply layer states.
            FLAG_UNCODED_PRODUCT_NOT_ESTABLISHED,
        }
        if set(flags) & blocking:
            return OUTCOME_NEEDS_REVIEW, NEEDS_REVIEW
        if variant is None or not product_resolved:
            return OUTCOME_NEEDS_REVIEW, NEEDS_REVIEW

        if existing_print is not None:
            # Identity already held and the evidence still agrees.
            return OUTCOME_NO_CHANGE, existing_print.verification_status
        if not creations:
            return OUTCOME_NO_CHANGE, VERIFIED
        return OUTCOME_CREATE, VERIFIED

    def _digest(self, url: str | None) -> str | None:
        if not url or self._digest_provider is None:
            return None
        return self._digest_provider(url)

    # -- source mappings, read-only ----------------------------------------
    def classify_lineage_less_mappings(
        self, planned: Iterable[PlannedPrint]
    ) -> list[ClassifiedMapping]:
        """Judge every lineage-less mapping against the planned prints.

        A lineage-less mapping is one with `card_print_id IS NULL`: it points
        at a legacy card but names no exact printing. These are the rows a
        future write step might one day attach, so a planner should say what
        it thinks of them - and nothing more. Nothing is attached, scored or
        edited here, and no classification feeds back into any print identity.
        """
        planned_list = list(planned)
        # How many official artworks each card code has in this run. A code
        # with siblings cannot be resolved from the code alone.
        variants_per_code: dict[str, set[str]] = {}
        for plan in planned_list:
            variants_per_code.setdefault(plan.card_code.upper(), set()).add(
                plan.official_asset_variant or "?"
            )
        planned_codes = set(variants_per_code)

        rows = self._session.execute(
            select(SourceCardMapping, Card, Source)
            .join(Card, Card.id == SourceCardMapping.card_id)
            .join(Source, Source.id == SourceCardMapping.source_id)
            .where(SourceCardMapping.card_print_id.is_(None))
        ).all()

        classified: list[ClassifiedMapping] = []
        for mapping, card, source in rows:
            legacy_code = (getattr(card, "card_code", None) or "").strip()
            upper = legacy_code.upper()
            if upper not in planned_codes:
                classification = MAPPING_UNRELATED
                reason = (
                    f"legacy card code {legacy_code or '<none>'} is not among the card codes "
                    "this run planned"
                )
            elif mapping.review_status == "rejected" or not mapping.is_active:
                classification = MAPPING_AMBIGUOUS
                reason = (
                    "the mapping names a planned card code but is "
                    f"{'rejected' if mapping.review_status == 'rejected' else 'inactive'}, "
                    "so it is not usable evidence without a human decision"
                )
            else:
                matched = self._matched_variant(mapping)
                if matched and matched in variants_per_code[upper]:
                    classification = MAPPING_EXACT_CANDIDATE
                    reason = (
                        "the mapping's own recorded Bandai artwork evidence names official "
                        f"artwork {matched}, which is one of this run's planned prints"
                    )
                elif len(variants_per_code[upper]) == 1:
                    classification = MAPPING_PROBABLE
                    reason = (
                        f"card code {legacy_code} has exactly one official artwork in this run, "
                        "so the mapping has only one print it could describe - but it carries "
                        "no artwork evidence of its own"
                    )
                else:
                    classification = MAPPING_AMBIGUOUS
                    reason = (
                        f"card code {legacy_code} has "
                        f"{len(variants_per_code[upper])} official artworks and the mapping "
                        "carries no evidence naming one of them"
                    )
            classified.append(
                ClassifiedMapping(
                    mapping_id=mapping.id,
                    source_name=getattr(source, "name", None),
                    source_card_id=mapping.source_card_id,
                    source_url=mapping.source_url,
                    legacy_card_code=legacy_code or None,
                    review_status=mapping.review_status,
                    classification=classification,
                    reason=reason,
                )
            )
        return classified

    @staticmethod
    def _matched_variant(mapping: SourceCardMapping) -> str | None:
        """The official artwork a mapping's *own* evidence already names.

        Read from the verification metadata the collectors already write
        (`matched_bandai_artwork`, e.g. 'OP01-001_p2'). Absent for most rows,
        which is the honest answer - it is why those become probable or
        ambiguous rather than exact candidates.
        """
        document = mapping.match_explanation_json or {}
        if not isinstance(document, dict):
            return None
        matched = document.get("matched_bandai_artwork")
        if not isinstance(matched, str) or not matched.strip():
            return None
        stem = matched.strip()
        code, sep, suffix = stem.partition("_p")
        if not sep:
            return "base"
        return f"p{suffix}" if suffix.isdigit() else None


def own_set_rarities_from_entries(
    entries: Iterable[OfficialCardEntry],
) -> dict[str, dict[str, frozenset[str]]]:
    """card code -> product code -> the distinct rarities that product publishes.

    Read only from entries that name exactly one coded product, the same
    reading plan_entry uses for an entry's product. Callers that plan a subset
    of a snapshot must pass the WHOLE snapshot here (as with sibling counts):
    a subset could hide an own-set rarity, and then the card stays a conflict,
    which fails closed.
    """
    seen: dict[str, dict[str, set[str]]] = {}
    for entry in entries:
        names = tuple(getattr(entry, "product_names", ()) or ())
        if len(names) != 1:
            continue
        code = product_code_from_display_name(names[0])
        rarity = (entry.rarity or "").strip()
        card_code = (entry.card_code or "").strip().upper()
        if not code or not rarity or not card_code:
            continue
        seen.setdefault(card_code, {}).setdefault(code.strip().upper(), set()).add(rarity)
    return {
        card: {product: frozenset(rs) for product, rs in by_product.items()}
        for card, by_product in seen.items()
    }


def plan_entries(
    session: Session,
    entries: Sequence[OfficialCardEntry],
    *,
    series_index: Sequence[OfficialSeries] = (),
    source_catalogue: str = "bandai_jp",
    digest_provider: DigestProvider | None = None,
    classify_mappings: bool = True,
    sibling_counts: dict[str, int] | None = None,
    authorised_uncoded_names: Iterable[str] | None = None,
    own_set_rarities: dict[str, dict[str, frozenset[str]]] | None = None,
) -> ImportPlan:
    """Plan a set of official entries, with sibling counts resolved for free.

    `sibling_counts` overrides the per-card-code artwork count that would
    otherwise be derived from `entries` alone. A run that plans a SUBSET of a
    snapshot - one product out of a catalogue, say - would otherwise report
    "Bandai publishes 1 official artwork for OP01-021" simply because the
    other artworks were filtered out before they got here, which is a
    statement about the filter and not about Bandai. Pass the counts measured
    over the whole snapshot and the flag stays true. It is advisory either
    way: FLAG_SIBLING_VARIANTS never gates an outcome.
    """
    planner = PrintImportPlanner(
        session,
        source_catalogue=source_catalogue,
        digest_provider=digest_provider,
        authorised_uncoded_names=authorised_uncoded_names,
        # Measured over `entries` unless the caller passes the whole snapshot's
        # (owner t648u transitions; see own_set_rarities_from_entries).
        own_set_rarities=(
            own_set_rarities if own_set_rarities is not None else own_set_rarities_from_entries(entries)
        ),
    )
    per_code: dict[str, int] = {}
    for entry in entries:
        key = (entry.card_code or "").strip().upper()
        per_code[key] = per_code.get(key, 0) + 1
    if sibling_counts:
        per_code = {**per_code, **sibling_counts}

    plan = ImportPlan()
    for entry in entries:
        plan.prints.append(
            planner.plan_entry(
                entry,
                series_index=series_index,
                sibling_count=per_code.get((entry.card_code or "").strip().upper(), 1),
            )
        )
    if classify_mappings:
        plan.mappings = planner.classify_lineage_less_mappings(plan.prints)
    plan.same_set_rarity_differences = planner.same_set_rarity_differences()
    return plan
