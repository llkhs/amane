"""library scrape mode

Revision ID: 538c6f57df3d
Revises: 335d6ba6c277
Create Date: 2027-01-01 03:49:22.168206
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from amane.enums import ScrapeMode

# revision identifiers, used by Alembic.
revision: str = "538c6f57df3d"
down_revision: str | None = "335d6ba6c277"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("libraries") as batch_op:
        batch_op.add_column(
            sa.Column(
                "scrape_mode",
                sa.Enum(*ScrapeMode.__members__, name="scrapemode"),
                nullable=False,
                server_default="ONLINE",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("libraries") as batch_op:
        batch_op.drop_column("scrape_mode")
