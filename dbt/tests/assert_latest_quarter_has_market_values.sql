{{ config(severity='warn') }}

-- Warns when the latest quarter has holdings without a loaded market value, e.g. before
-- the FI market values have been backfilled. The dashboard shows these as unavailable.
select quarter_end, count(*) as holdings_without_market_value
from {{ ref('mv_holdings_by_quarter') }}
where quarter_end = (select max(quarter_end) from {{ ref('mv_holdings_by_quarter') }})
  and market_value_sek is null
group by quarter_end
