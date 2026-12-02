"""Remove the unused updated_at timestamp from generation_stats.

Generation stats are inserted once and never updated. Keep created_at as the
timestamp of the analytical record's creation. Existing updated_at values are discarded.
"""

from alembic import context, op

revision = '20261202_01'
down_revision = '20261113_01'
branch_labels = None
depends_on = None


def upgrade() -> None:
    schema = context.get_context().version_table_schema
    op.drop_column('generation_stats', 'updated_at', schema=schema)
