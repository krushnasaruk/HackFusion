"""Additive Phase 5 migration allowing Telegram clarification state in sessions.

Revision ID: 0003_phase5_clarification
Revises: 0002_phase4_master_data
Create Date: 2026-12-03 21:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003_phase5_clarification"
down_revision: str | Sequence[str] | None = "0002_phase4_master_data"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Allow 'clarification' conversation state cleanly without touching rows."""
    op.drop_constraint(
        "valid_state",
        "conversation_sessions",
        type_="check",
    )
    op.create_check_constraint(
        "valid_state",
        "conversation_sessions",
        "current_state IN ("
        "'idle', 'language_selection', 'description', 'clarification', "
        "'category', 'location', 'urgency', 'confirmation', 'completed', 'cancelled'"
        ")",
    )


def downgrade() -> None:
    """Safely map any 'clarification' state back to 'description' and restore check."""
    op.execute(
        "UPDATE conversation_sessions "
        "SET current_state = 'description' "
        "WHERE current_state = 'clarification'"
    )
    op.drop_constraint(
        "valid_state",
        "conversation_sessions",
        type_="check",
    )
    op.create_check_constraint(
        "valid_state",
        "conversation_sessions",
        "current_state IN ("
        "'idle', 'language_selection', 'description', 'category', "
        "'location', 'urgency', 'confirmation', 'completed', 'cancelled'"
        ")",
    )
