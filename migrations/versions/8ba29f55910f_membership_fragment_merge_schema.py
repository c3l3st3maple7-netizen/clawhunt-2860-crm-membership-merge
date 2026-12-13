"""membership fragment merge schema

Revision ID: 8ba29f55910f
Revises: 
Create Date: 2026-12-13 13:40:01.906873
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '8ba29f55910f'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The exclusion constraint compares uuid columns with "=" inside a GiST index,
    # which PostgreSQL only supports through btree_gist. On the client's own
    # cluster the extension is installed once by the DBA; CREATE EXTENSION IF NOT
    # EXISTS is a no-op after that.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.create_table('crm_company',
    sa.Column('name', sa.String(length=255), nullable=False),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('org_id', sa.UUID(), nullable=False),
    sa.Column('site_id', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_by', sa.String(length=128), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_crm_company_org_id'), 'crm_company', ['org_id'], unique=False)
    op.create_index('ix_crm_company_org_name', 'crm_company', ['org_id', 'name'], unique=False)
    op.create_table('crm_contract',
    sa.Column('company_id', sa.UUID(), nullable=False),
    sa.Column('contract_no', sa.String(length=64), nullable=False),
    sa.Column('amount_fen', sa.BigInteger(), nullable=False),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('org_id', sa.UUID(), nullable=False),
    sa.Column('site_id', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_by', sa.String(length=128), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['company_id'], ['crm_company.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_crm_contract_org_id'), 'crm_contract', ['org_id'], unique=False)
    op.create_index('uq_crm_contract_org_no', 'crm_contract', ['org_id', 'contract_no'], unique=True, postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_table('crm_membership',
    sa.Column('company_id', sa.UUID(), nullable=False),
    sa.Column('tier', sa.String(length=32), nullable=False),
    sa.Column('start_date', sa.Date(), nullable=False),
    sa.Column('end_date', sa.Date(), nullable=False),
    sa.Column('contract_id', sa.UUID(), nullable=True),
    sa.Column('seat_count', sa.Integer(), nullable=False),
    sa.Column('annual_fee_fen', sa.BigInteger(), nullable=False),
    sa.Column('renewal_of_id', sa.UUID(), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('merged_into_id', sa.UUID(), nullable=True),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('org_id', sa.UUID(), nullable=False),
    sa.Column('site_id', sa.UUID(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_by', sa.String(length=128), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
    postgresql.ExcludeConstraint((sa.column('company_id'), '='), (sa.column('tier'), '='), (sa.text("daterange(start_date, end_date, '[]')"), '&&'), where=sa.text("deleted_at IS NULL AND status <> 'terminated'"), using='gist', name='excl_crm_membership_effective_period'),
    sa.CheckConstraint("status IN ('pending', 'active', 'expired', 'terminated')", name='ck_crm_membership_status'),
    sa.CheckConstraint('end_date >= start_date', name='ck_crm_membership_period'),
    sa.ForeignKeyConstraint(['company_id'], ['crm_company.id'], ),
    sa.ForeignKeyConstraint(['contract_id'], ['crm_contract.id'], ),
    sa.ForeignKeyConstraint(['merged_into_id'], ['crm_membership.id'], ),
    sa.ForeignKeyConstraint(['renewal_of_id'], ['crm_membership.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_crm_membership_org_company', 'crm_membership', ['org_id', 'company_id'], unique=False)
    op.create_index('ix_crm_membership_org_company_tier', 'crm_membership', ['org_id', 'company_id', 'tier'], unique=False)
    op.create_index(op.f('ix_crm_membership_org_id'), 'crm_membership', ['org_id'], unique=False)
    op.create_index('ix_crm_membership_org_renewal', 'crm_membership', ['org_id', 'renewal_of_id'], unique=False)
    # ### end Alembic commands ###


def downgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_index('ix_crm_membership_org_renewal', table_name='crm_membership')
    op.drop_index(op.f('ix_crm_membership_org_id'), table_name='crm_membership')
    op.drop_index('ix_crm_membership_org_company_tier', table_name='crm_membership')
    op.drop_index('ix_crm_membership_org_company', table_name='crm_membership')
    op.drop_table('crm_membership')
    op.drop_index('uq_crm_contract_org_no', table_name='crm_contract', postgresql_where=sa.text('deleted_at IS NULL'))
    op.drop_index(op.f('ix_crm_contract_org_id'), table_name='crm_contract')
    op.drop_table('crm_contract')
    op.drop_index('ix_crm_company_org_name', table_name='crm_company')
    op.drop_index(op.f('ix_crm_company_org_id'), table_name='crm_company')
    op.drop_table('crm_company')
    # ### end Alembic commands ###
