"""Advertised inference operations and independent semantic check identity."""

from alembic import op

revision = "0007_intelligence"
down_revision = "0006_plan_runs"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
      ALTER TABLE datalift.gpu_workers ADD COLUMN capabilities jsonb NOT NULL
        DEFAULT '{"protocol_version": 1,"operations":["text_to_image"]}'::jsonb;
      INSERT INTO datalift.adapters(id,kind,name,version,capabilities,cost_model,enabled)
        VALUES ('diffusers_img2img','generator','SDXL image conditioning','1',
          '{"modes":["vary","edit"],"operation":"image_to_image"}',
          '{"credits_per_unit": 1,"seconds_per_unit": 60}',false);
      INSERT INTO datalift.verifier_checks(id,name,description,severity_default)
        VALUES ('S01','Semantic requirements',
          'Independent class and visual requirement evidence','hard');
    """)


def downgrade():
    op.execute("ALTER TABLE datalift.gpu_workers DROP COLUMN capabilities")
    # Keep check/model registry identities if referenced by historical evidence.
