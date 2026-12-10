select
    quarter_end,
    fund_name,
    sum(market_value_sek) as market_value_sek
from {{ ref('mv_holdings_by_quarter') }}
where quarter_end = (select max(quarter_end) from {{ ref('mv_holdings_by_quarter') }})
group by quarter_end, fund_name
