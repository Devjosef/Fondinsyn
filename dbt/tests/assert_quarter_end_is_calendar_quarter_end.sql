-- The app maps quarter-end dates to quarter ids; any other date is silently dropped.
select quarter_end
from {{ ref('mv_holdings_by_quarter') }}
where quarter_end is not null
  and quarter_end <> (date_trunc('quarter', quarter_end) + interval '3 months' - interval '1 day')::date
group by quarter_end
