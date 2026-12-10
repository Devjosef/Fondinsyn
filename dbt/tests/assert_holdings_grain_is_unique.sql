-- Holdings must be unique per fund, instrument and quarter, as the ETL upsert assumes.
select fund_id, asset_id, quarter_end
from {{ ref('stg_holdings') }}
group by fund_id, asset_id, quarter_end
having count(*) > 1
