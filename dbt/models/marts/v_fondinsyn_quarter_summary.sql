select
    quarter_end,
    sum(market_value_sek) as market_value_sek,
    count(distinct fund_name)::integer as fund_count,
    count(distinct isin)::integer as instrument_count
from {{ ref('mv_holdings_by_quarter') }}
group by quarter_end
