select
    id as fund_id,
    name as fund_name,
    provider
from {{ source('raw', 'funds') }}
