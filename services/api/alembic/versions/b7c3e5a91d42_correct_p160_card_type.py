"""Correct the card type stored for canonical card 8057 (P-160).

Bandai's Card List published the category of P-160 with a doubled suffix, and
the catalogue import stored it as written. This revision changes that one
value to 'Character', the spelling every other Character card carries.

Exactly one row may change, in either direction. The update matches on the
card id AND the card code AND the type currently stored, and the step raises
when it changes anything other than one row, so a database where the card
holds some other value (or a second row somehow matched) stops here instead of
being rewritten. A database that holds neither card id 8057 nor card code
P-160, such as a fresh or test database, has nothing to correct and is left
unchanged.

The check runs inside the database as one anonymous block, so the offline SQL
plan the apply-migration runbook shows (and hashes) is the exact statement
that runs, with the same one-row check. Applied through that runbook (the
owner approves the dry run and the apply). Nothing is inserted or deleted, and
updated_at is not touched.
"""

from alembic import op

revision: str = "b7c3e5a91d42"
down_revision: str = "e216c1c45131"
branch_labels = None
depends_on = None

CARD_ID = 8057
CARD_CODE = "P-160"
STORED_TYPE = "キャラクタークター"
CORRECT_TYPE = "Character"


def _change(current: str, new: str) -> str:
    return f"""
DO $$
DECLARE
    present integer;
    changed integer;
BEGIN
    SELECT count(*) INTO present FROM canonical_cards
        WHERE id = {CARD_ID} OR card_code = '{CARD_CODE}';
    IF present = 0 THEN
        RETURN;
    END IF;
    UPDATE canonical_cards SET card_type = '{new}'
        WHERE id = {CARD_ID} AND card_code = '{CARD_CODE}' AND card_type = '{current}';
    GET DIAGNOSTICS changed = ROW_COUNT;
    IF changed <> 1 THEN
        RAISE EXCEPTION 'canonical card {CARD_ID} ({CARD_CODE}) card type change matched % rows, expected exactly 1', changed;
    END IF;
END
$$;
"""


def upgrade():
    op.execute(_change(STORED_TYPE, CORRECT_TYPE))


def downgrade():
    op.execute(_change(CORRECT_TYPE, STORED_TYPE))
