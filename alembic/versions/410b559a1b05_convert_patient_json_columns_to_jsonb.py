"""convert patient json columns to jsonb

Revision ID: 410b559a1b05
Revises: 9686e107a7fb
Create Date: 2026-08-26 16:53:36.257658
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = '410b559a1b05'
down_revision: str | None = '9686e107a7fb'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # op.alter_column emits a bare ALTER TYPE, which Postgres rejects on a
    # non-empty table: there is no implicit json -> jsonb cast. The USING
    # clause is required, so this is raw SQL rather than the Alembic helper.
    # Same approach as b80721178fbd for trials.conditions/locations.
    op.execute("ALTER TABLE patients ALTER COLUMN conditions TYPE jsonb USING conditions::jsonb")
    op.execute("ALTER TABLE patients ALTER COLUMN medications TYPE jsonb USING medications::jsonb")
    op.execute("ALTER TABLE patients ALTER COLUMN lab_values TYPE jsonb USING lab_values::jsonb")


def downgrade() -> None:
    # Reversible, but lossy in principle: jsonb has already normalised key
    # order and whitespace, so the original bytes are not recoverable.
    op.execute("ALTER TABLE patients ALTER COLUMN conditions TYPE json USING conditions::json")
    op.execute("ALTER TABLE patients ALTER COLUMN medications TYPE json USING medications::json")
    op.execute("ALTER TABLE patients ALTER COLUMN lab_values TYPE json USING lab_values::json")
