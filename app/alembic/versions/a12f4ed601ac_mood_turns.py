"""Scope mood transitions to a chat and deduplicate completed turns."""
from alembic import op
import sqlalchemy as sa

revision = "a12f4ed601ac"
down_revision = "fbba01502b4c"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("user_mood_state", sa.Column("last_session_id", sa.Integer()))
    op.add_column("mood_history", sa.Column("session_id", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("mood_history", sa.Column("turn_key", sa.String(64)))
    # Legacy rows have NULL keys and stay distinct.
    op.create_index("uq_mood_turn", "mood_history", ["user_id", "session_id", "turn_key"], unique=True)


def downgrade():
    op.drop_index("uq_mood_turn", table_name="mood_history")
    op.drop_column("mood_history", "turn_key")
    op.drop_column("mood_history", "session_id")
    op.drop_column("user_mood_state", "last_session_id")
