"""initial schema

Revision ID: 0001
Revises: 
Create Date: 2026-12-23

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0001'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('action_checks',
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('checked_at', sa.DateTime(), nullable=False),
    sa.Column('fetched_at', sa.DateTime(), nullable=True),
    sa.Column('error', sa.Text(), server_default='', nullable=False),
    sa.PrimaryKeyConstraint('ticker')
    )
    op.create_table('advice_calls',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('report_id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=20), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('name', sa.Text(), nullable=True),
    sa.Column('action', sa.String(length=10), nullable=False),
    sa.Column('size_hint', sa.Text(), nullable=False),
    sa.Column('rationale', sa.Text(), nullable=False),
    sa.Column('last_affirmed_at', sa.DateTime(), nullable=True),
    sa.Column('times_affirmed', sa.Integer(), server_default='1', nullable=False),
    sa.Column('reversed_at', sa.DateTime(), nullable=True),
    sa.Column('superseded_at', sa.DateTime(), nullable=True),
    sa.Column('horizon_date', sa.Date(), nullable=True),
    sa.Column('price_at_call', sa.Float(), nullable=True),
    sa.Column('level', sa.Float(), nullable=True),
    sa.Column('currency', sa.String(length=10), nullable=False),
    sa.Column('declined_at', sa.DateTime(), nullable=True),
    sa.Column('declined_reason', sa.Text(), server_default='', nullable=False),
    sa.Column('disputed_at', sa.DateTime(), nullable=True),
    sa.Column('dispute', sa.Text(), server_default='', nullable=False),
    sa.Column('dispute_answer', sa.Text(), server_default='', nullable=False),
    sa.Column('dispute_answered_report_id', sa.Integer(), nullable=True),
    sa.Column('dispute_answered_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('advice_calls', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_advice_calls_kind'), ['kind'], unique=False)
        batch_op.create_index(batch_op.f('ix_advice_calls_report_id'), ['report_id'], unique=False)

    op.create_table('advisor_questions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('model', sa.String(length=100), nullable=False),
    sa.Column('question', sa.Text(), nullable=False),
    sa.Column('answer', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('advisor_reports',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=20), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('model', sa.String(length=100), nullable=False),
    sa.Column('digest', sa.Text(), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('calls_extracted_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('advisor_reports', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_advisor_reports_kind'), ['kind'], unique=False)

    op.create_table('alerts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('rule', sa.Enum('PRICE_ABOVE', 'PRICE_BELOW', 'DAY_GAIN', 'DAY_LOSS', 'COST_ABOVE', 'COST_BELOW', name='alertrule'), nullable=False),
    sa.Column('threshold', sa.Float(), nullable=False),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('triggered_at', sa.DateTime(), nullable=True),
    sa.Column('triggered_price', sa.Float(), nullable=True),
    sa.Column('repeat', sa.Boolean(), server_default='0', nullable=False),
    sa.Column('session_only', sa.Boolean(), server_default='0', nullable=False),
    sa.Column('triggered_session', sa.Date(), nullable=True),
    sa.Column('seen_at', sa.DateTime(), nullable=True),
    sa.Column('pushed_at', sa.DateTime(), nullable=True),
    sa.Column('push_attempts', sa.Integer(), server_default='0', nullable=False),
    sa.Column('watchlist_item_id', sa.Integer(), nullable=True),
    sa.Column('advice_call_id', sa.Integer(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('alerts', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_alerts_advice_call_id'), ['advice_call_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_alerts_ticker'), ['ticker'], unique=False)
        batch_op.create_index(batch_op.f('ix_alerts_watchlist_item_id'), ['watchlist_item_id'], unique=False)

    op.create_table('candidates',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('source', sa.String(length=12), nullable=False),
    sa.Column('theme', sa.Text(), nullable=False),
    sa.Column('thesis', sa.Text(), nullable=False),
    sa.Column('evidence_url', sa.Text(), nullable=False),
    sa.Column('evidence_title', sa.Text(), nullable=False),
    sa.Column('rationale', sa.Text(), nullable=True),
    sa.Column('sector', sa.Text(), nullable=False),
    sa.Column('last_price', sa.Float(), nullable=True),
    sa.Column('currency', sa.String(length=10), nullable=False),
    sa.Column('market_cap', sa.Float(), nullable=True),
    sa.Column('pe_ratio', sa.Float(), nullable=True),
    sa.Column('dividend_yield_pct', sa.Float(), nullable=True),
    sa.Column('week52_low', sa.Float(), nullable=True),
    sa.Column('week52_high', sa.Float(), nullable=True),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.Column('dismiss_reason', sa.String(length=20), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('resolved_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('ticker', name='uq_candidate_ticker')
    )
    with op.batch_alter_table('candidates', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_candidates_status'), ['status'], unique=False)

    op.create_table('cash_flows',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('amount', sa.Float(), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.Column('kind', sa.String(length=16), server_default='deposit', nullable=False),
    sa.Column('pair_id', sa.Integer(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('cash_flows', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_cash_flows_date'), ['date'], unique=False)
        batch_op.create_index(batch_op.f('ix_cash_flows_pair_id'), ['pair_id'], unique=False)

    op.create_table('daily_briefs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('model', sa.String(length=100), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('date', name='uq_daily_brief_date')
    )
    with op.batch_alter_table('daily_briefs', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_daily_briefs_date'), ['date'], unique=False)

    op.create_table('dividend_decisions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('ex_date', sa.Date(), nullable=False),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.Column('transaction_id', sa.Integer(), nullable=True),
    sa.Column('decided_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('ticker', 'ex_date', name='uq_dividend_decisions_ticker_ex_date')
    )
    with op.batch_alter_table('dividend_decisions', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_dividend_decisions_ticker'), ['ticker'], unique=False)
        batch_op.create_index(batch_op.f('ix_dividend_decisions_transaction_id'), ['transaction_id'], unique=False)

    op.create_table('dividend_events',
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('ex_date', sa.Date(), nullable=False),
    sa.Column('amount', sa.Float(), nullable=False),
    sa.Column('currency', sa.String(length=8), server_default='', nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('ticker', 'ex_date')
    )
    op.create_table('goal_eta_log',
    sa.Column('month', sa.String(length=7), nullable=False),
    sa.Column('logged_on', sa.Date(), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('wealth', sa.Float(), nullable=False),
    sa.Column('target_amount', sa.Float(), nullable=False),
    sa.Column('planned_monthly', sa.Float(), nullable=True),
    sa.Column('pace_monthly', sa.Float(), nullable=True),
    sa.Column('eta_plan_months', sa.Integer(), nullable=True),
    sa.Column('eta_plan_date', sa.String(length=7), nullable=True),
    sa.Column('eta_pace_months', sa.Integer(), nullable=True),
    sa.Column('eta_pace_date', sa.String(length=7), nullable=True),
    sa.PrimaryKeyConstraint('month')
    )
    op.create_table('goal_plans',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('anchored_on', sa.Date(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('wealth', sa.Float(), nullable=False),
    sa.Column('contribution', sa.Float(), nullable=False),
    sa.Column('schedule', sa.Text(), server_default='', nullable=False),
    sa.Column('expected_return_pct', sa.Float(), nullable=False),
    sa.Column('target_amount', sa.Float(), nullable=False),
    sa.Column('target_date', sa.String(length=7), nullable=False),
    sa.Column('plan_source', sa.String(length=12), nullable=False),
    sa.Column('eta_months', sa.Integer(), nullable=True),
    sa.Column('eta_date', sa.String(length=7), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('anchored_on', 'contribution', 'expected_return_pct', 'target_amount', 'target_date', 'schedule', name='uq_goal_plans_same_day')
    )
    with op.batch_alter_table('goal_plans', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_goal_plans_anchored_on'), ['anchored_on'], unique=False)

    op.create_table('investor_notes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=True),
    sa.Column('theme_id', sa.Integer(), nullable=True),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('standing', sa.Boolean(), server_default='0', nullable=False),
    sa.Column('acknowledged_report_id', sa.Integer(), nullable=True),
    sa.Column('acknowledged_at', sa.DateTime(), nullable=True),
    sa.Column('acknowledged_by', sa.Text(), server_default='', nullable=False),
    sa.Column('archived_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('investor_notes', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_investor_notes_theme_id'), ['theme_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_investor_notes_ticker'), ['ticker'], unique=False)

    op.create_table('news_articles',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('url', sa.Text(), nullable=False),
    sa.Column('title', sa.Text(), nullable=False),
    sa.Column('source', sa.String(length=100), nullable=False),
    sa.Column('published_at', sa.DateTime(), nullable=True),
    sa.Column('fetched_at', sa.DateTime(), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('summary', sa.Text(), nullable=True),
    sa.Column('sentiment', sa.String(length=10), nullable=True),
    sa.Column('sentiment_score', sa.Float(), nullable=True),
    sa.Column('sentiment_rationale', sa.Text(), nullable=True),
    sa.Column('sentiment_model', sa.String(length=100), nullable=True),
    sa.Column('analyzed_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('ticker', 'url', name='uq_news_ticker_url')
    )
    with op.batch_alter_table('news_articles', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_news_articles_ticker'), ['ticker'], unique=False)

    op.create_table('news_briefs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('model', sa.String(length=100), nullable=False),
    sa.Column('article_count', sa.Integer(), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('news_briefs', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_news_briefs_ticker'), ['ticker'], unique=False)

    op.create_table('news_fetch_failures',
    sa.Column('url', sa.Text(), nullable=False),
    sa.Column('failed_at', sa.DateTime(), nullable=False),
    sa.Column('error', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('url')
    )
    op.create_table('open_orders',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('side', sa.String(length=4), nullable=False),
    sa.Column('order_type', sa.String(length=6), nullable=False),
    sa.Column('quantity', sa.Float(), nullable=False),
    sa.Column('limit_price', sa.Float(), nullable=True),
    sa.Column('currency', sa.String(length=10), nullable=False),
    sa.Column('placed_at', sa.Date(), nullable=False),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('resolved_at', sa.DateTime(), nullable=True),
    sa.Column('filled_transaction_id', sa.Integer(), nullable=True),
    sa.Column('advice_call_id', sa.Integer(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('open_orders', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_open_orders_advice_call_id'), ['advice_call_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_open_orders_status'), ['status'], unique=False)
        batch_op.create_index(batch_op.f('ix_open_orders_ticker'), ['ticker'], unique=False)

    op.create_table('other_asset_values',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('asset_id', sa.Integer(), nullable=False),
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('value', sa.Float(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('asset_id', 'date', name='uq_other_asset_values_asset_date')
    )
    with op.batch_alter_table('other_asset_values', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_other_asset_values_asset_id'), ['asset_id'], unique=False)

    op.create_table('other_assets',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('price_history',
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('close', sa.Float(), nullable=False),
    sa.Column('low', sa.Float(), nullable=True),
    sa.Column('high', sa.Float(), nullable=True),
    sa.PrimaryKeyConstraint('ticker', 'date')
    )
    op.create_table('sentiment_snapshots',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('label', sa.String(length=10), nullable=False),
    sa.Column('avg_score', sa.Float(), nullable=False),
    sa.Column('analyzed', sa.Integer(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('ticker', 'date', name='uq_sentiment_ticker_date')
    )
    with op.batch_alter_table('sentiment_snapshots', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_sentiment_snapshots_ticker'), ['ticker'], unique=False)

    op.create_table('settings',
    sa.Column('key', sa.String(length=50), nullable=False),
    sa.Column('value', sa.Text(), nullable=False),
    sa.PrimaryKeyConstraint('key')
    )
    op.create_table('snapshots',
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('total_value', sa.Float(), nullable=False),
    sa.Column('cost_basis', sa.Float(), nullable=False),
    sa.PrimaryKeyConstraint('date')
    )
    op.create_table('split_decisions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('effective_date', sa.Date(), nullable=False),
    sa.Column('ratio', sa.Float(), nullable=False),
    sa.Column('status', sa.String(length=10), nullable=False),
    sa.Column('decided_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('ticker', 'effective_date', 'ratio', name='uq_split_decisions_ticker_date_ratio')
    )
    with op.batch_alter_table('split_decisions', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_split_decisions_ticker'), ['ticker'], unique=False)

    op.create_table('split_events',
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('ratio', sa.Float(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('ticker', 'date')
    )
    op.create_table('themes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=60), nullable=False),
    sa.Column('cap_pct', sa.Float(), nullable=True),
    sa.Column('color', sa.Integer(), server_default='0', nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name', name='uq_themes_name')
    )
    op.create_table('ticker_meta',
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('currency', sa.String(length=8), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('ticker')
    )
    op.create_table('transactions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('type', sa.Enum('BUY', 'SELL', 'DIVIDEND', 'RSU', name='txtype'), nullable=False),
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('quantity', sa.Float(), nullable=False),
    sa.Column('price', sa.Float(), nullable=False),
    sa.Column('fees', sa.Float(), nullable=False),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('advice_call_id', sa.Integer(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('transactions', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_transactions_advice_call_id'), ['advice_call_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_transactions_ticker'), ['ticker'], unique=False)

    op.create_table('watchlist',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('target_price', sa.Float(), nullable=True),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.Column('added_at', sa.DateTime(), nullable=False),
    sa.Column('zone_low', sa.Float(), nullable=True),
    sa.Column('zone_high', sa.Float(), nullable=True),
    sa.Column('invalidation', sa.Float(), nullable=True),
    sa.Column('next_event', sa.Text(), nullable=False),
    sa.Column('next_event_date', sa.Date(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('ticker', name='uq_watchlist_ticker')
    )
    op.create_table('ticker_themes',
    sa.Column('ticker', sa.String(length=20), nullable=False),
    sa.Column('theme_id', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['theme_id'], ['themes.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('ticker')
    )
    with op.batch_alter_table('ticker_themes', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_ticker_themes_theme_id'), ['theme_id'], unique=False)



def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('ticker_themes', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_ticker_themes_theme_id'))

    op.drop_table('ticker_themes')
    op.drop_table('watchlist')
    with op.batch_alter_table('transactions', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_transactions_ticker'))
        batch_op.drop_index(batch_op.f('ix_transactions_advice_call_id'))

    op.drop_table('transactions')
    op.drop_table('ticker_meta')
    op.drop_table('themes')
    op.drop_table('split_events')
    with op.batch_alter_table('split_decisions', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_split_decisions_ticker'))

    op.drop_table('split_decisions')
    op.drop_table('snapshots')
    op.drop_table('settings')
    with op.batch_alter_table('sentiment_snapshots', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_sentiment_snapshots_ticker'))

    op.drop_table('sentiment_snapshots')
    op.drop_table('price_history')
    op.drop_table('other_assets')
    with op.batch_alter_table('other_asset_values', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_other_asset_values_asset_id'))

    op.drop_table('other_asset_values')
    with op.batch_alter_table('open_orders', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_open_orders_ticker'))
        batch_op.drop_index(batch_op.f('ix_open_orders_status'))
        batch_op.drop_index(batch_op.f('ix_open_orders_advice_call_id'))

    op.drop_table('open_orders')
    op.drop_table('news_fetch_failures')
    with op.batch_alter_table('news_briefs', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_news_briefs_ticker'))

    op.drop_table('news_briefs')
    with op.batch_alter_table('news_articles', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_news_articles_ticker'))

    op.drop_table('news_articles')
    with op.batch_alter_table('investor_notes', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_investor_notes_ticker'))
        batch_op.drop_index(batch_op.f('ix_investor_notes_theme_id'))

    op.drop_table('investor_notes')
    with op.batch_alter_table('goal_plans', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_goal_plans_anchored_on'))

    op.drop_table('goal_plans')
    op.drop_table('goal_eta_log')
    op.drop_table('dividend_events')
    with op.batch_alter_table('dividend_decisions', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_dividend_decisions_transaction_id'))
        batch_op.drop_index(batch_op.f('ix_dividend_decisions_ticker'))

    op.drop_table('dividend_decisions')
    with op.batch_alter_table('daily_briefs', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_daily_briefs_date'))

    op.drop_table('daily_briefs')
    with op.batch_alter_table('cash_flows', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_cash_flows_pair_id'))
        batch_op.drop_index(batch_op.f('ix_cash_flows_date'))

    op.drop_table('cash_flows')
    with op.batch_alter_table('candidates', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_candidates_status'))

    op.drop_table('candidates')
    with op.batch_alter_table('alerts', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_alerts_watchlist_item_id'))
        batch_op.drop_index(batch_op.f('ix_alerts_ticker'))
        batch_op.drop_index(batch_op.f('ix_alerts_advice_call_id'))

    op.drop_table('alerts')
    with op.batch_alter_table('advisor_reports', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_advisor_reports_kind'))

    op.drop_table('advisor_reports')
    op.drop_table('advisor_questions')
    with op.batch_alter_table('advice_calls', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_advice_calls_report_id'))
        batch_op.drop_index(batch_op.f('ix_advice_calls_kind'))

    op.drop_table('advice_calls')
    op.drop_table('action_checks')
