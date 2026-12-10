select
    fund_id,
    asset_id,
    sum(weight)::numeric(10, 6) as portfolio_weight,
    case
        when bool_or(market_value_sek is not null) then sum(market_value_sek)
    end as market_value_sek,
    quarter_end
from {{ source('raw', 'holding_lines') }}
group by
    fund_id,
    asset_id,
    quarter_end
