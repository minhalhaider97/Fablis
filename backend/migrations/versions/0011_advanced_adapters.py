"""Register disabled opt-in conditioned adapters; never certify their quality."""

from alembic import op

revision = "0011_advanced_adapters"
down_revision = "0010_request_overrides"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""INSERT INTO datalift.adapters(id,kind,name,version,capabilities,cost_model,enabled)
        VALUES ('diffusers_ip_adapter','generator','SDXL IP-Adapter (experimental)','1',
          '{"modes": ["create","vary"],"operation": "ip_adapter","experimental": true}',
          '{"credits_per_unit": 1,"seconds_per_unit": null}',false),
        ('diffusers_controlnet','generator','SDXL Canny ControlNet (experimental)','1',
          '{"modes": ["create","vary"],"operation": "controlnet_canny","experimental": true}',
          '{"credits_per_unit": 1,"seconds_per_unit": null}',false)
        ON CONFLICT(id) DO NOTHING""")


def downgrade():
    # Retain IDs referenced by immutable plan history.
    op.execute("""UPDATE datalift.adapters SET enabled=false WHERE id IN
        ('diffusers_ip_adapter','diffusers_controlnet')""")
