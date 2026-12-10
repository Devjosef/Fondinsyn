{{
    config(
        materialized='table',
        indexes=[
            {'columns': ['isin', 'fund_name', 'security_name']},
            {'columns': ['quarter_end']},
        ],
    )
}}

-- market_value_sek is the value reported by FI, and stays NULL where it was never loaded.
-- qoq_delta is the percentage change in market value from the same fund's holding in the
-- previous calendar quarter; NULL when either value is missing or there is no such holding.
with holdings as (
    select
        fund_id,
        asset_id,
        portfolio_weight,
        market_value_sek,
        quarter_end,
        (date_trunc('quarter', quarter_end) - interval '1 day')::date as previous_quarter_end
    from {{ ref('stg_holdings') }}
)

select
    coalesce(a.isin, 'N/A') as isin,
    coalesce(f.fund_name, 'Unknown Fund') as fund_name,
    coalesce(a.security_name, 'Unknown Asset') as security_name,
    h.market_value_sek,
    coalesce(h.portfolio_weight, 0) as portfolio_weight,
    case
        when h.market_value_sek is not null and previous.market_value_sek > 0
            then round((h.market_value_sek - previous.market_value_sek) / previous.market_value_sek * 100, 4)
    end as qoq_delta,
    h.quarter_end
from holdings as h
left join {{ ref('stg_funds') }} as f on h.fund_id = f.fund_id
left join {{ ref('stg_assets') }} as a on h.asset_id = a.asset_id
left join {{ ref('stg_holdings') }} as previous
    on h.fund_id = previous.fund_id
    and h.asset_id = previous.asset_id
    and h.previous_quarter_end = previous.quarter_end
