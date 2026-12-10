select
    id as asset_id,
    ticker as isin,
    name as security_name
from {{ source('raw', 'assets') }}
