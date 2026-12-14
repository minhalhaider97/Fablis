"""Register CPU compositing behind the experimental preview quality gate."""

from alembic import op

revision = "0012_composite_adapter"
down_revision = "0011_advanced_adapters"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""INSERT INTO datalift.adapters(id,kind,name,version,capabilities,cost_model,enabled)
        VALUES ('procedural_composite','generator','Binary cutout compositing (experimental)','1',
          '{"modes": ["composite"],"operation": "composite","experimental": true}',
          '{"credits_per_unit": 1,"seconds_per_unit": 2}',true) ON CONFLICT(id) DO NOTHING""")


def downgrade():
    op.execute("UPDATE datalift.adapters SET enabled=false WHERE id='procedural_composite'")
