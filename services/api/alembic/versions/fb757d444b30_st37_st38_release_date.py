"""Date the ST-37 and ST-38 JP start decks from the official Bandai product pages.

Frozen input: docs/evidence/st37-st38-release-date-2026-12-14.json. Same pattern as
e216c1c45131: catalogue + official code is the match, only an existing undated
product is updated, nothing is inserted or deleted. The ST-37 and ST-38 release
products are created by the st-37 and st-38 catalogue imports; on a database
without them this revision changes no rows. Applied through the apply-migration
runbook (owner approves the dry run and the apply).
"""

from datetime import date

from alembic import op
import sqlalchemy as sa

revision: str = "fb757d444b30"
down_revision: str = "b7c3e5a91d42"
branch_labels = None
depends_on = None

# (source catalogue, official code, authoritative date, accepted classification)
ACCEPTED_RELEASE_DATES = (
    ("bandai_jp", "ST-37", "2026-12-19", "DATE_VERIFIED_SINGLE_SOURCE"),
    ("bandai_jp", "ST-38", "2026-12-19", "DATE_VERIFIED_SINGLE_SOURCE"),
)


def _products():
    return sa.table(
        "release_products",
        sa.column("source_catalogue", sa.String(16)),
        sa.column("official_code", sa.String(32)),
        sa.column("released_on", sa.Date()),
        sa.column("release_date_source", sa.String(32)),
    )


def upgrade():
    # A Core table has no application onupdate hooks: updated_at is preserved.
    products = _products()
    for catalogue, code, released_on, source in ACCEPTED_RELEASE_DATES:
        op.execute(
            products.update()
            .where(
                products.c.source_catalogue == catalogue,
                products.c.official_code == code,
                products.c.released_on.is_(None),
            )
            .values(released_on=date.fromisoformat(released_on), release_date_source=source)
        )


def downgrade():
    products = _products()
    for catalogue, code, released_on, source in ACCEPTED_RELEASE_DATES:
        op.execute(
            products.update()
            .where(
                products.c.source_catalogue == catalogue,
                products.c.official_code == code,
                products.c.released_on == date.fromisoformat(released_on),
                products.c.release_date_source == source,
            )
            .values(released_on=None, release_date_source=None)
        )
