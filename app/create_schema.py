from sqlalchemy import text

from app.database.connection import create_database_engine
from app.database.models import Base


def main() -> None:
    engine = create_database_engine()

    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS raw"))
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS control"))

    Base.metadata.create_all(engine)

    # create_all does not alter existing tables; keep timestamps NULL on old rows rather than backfilling migration time (historical FI quarters).
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE raw.holdings ADD COLUMN IF NOT EXISTS market_value_sek NUMERIC(20, 2)"
        ))
        for column in (
            "fi_fund_id VARCHAR(20)",
            "fund_isin VARCHAR(12)",
            "created_at TIMESTAMPTZ",
            "updated_at TIMESTAMPTZ",
        ):
            conn.execute(text(f"ALTER TABLE raw.funds ADD COLUMN IF NOT EXISTS {column}"))
        conn.execute(text("ALTER TABLE raw.funds ALTER COLUMN created_at SET DEFAULT now()"))
        # Enforce append-only history on raw.holding_lines.
        conn.execute(text("""
            CREATE OR REPLACE FUNCTION raw.reject_holding_line_change() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'raw.holding_lines is insert-only (% rejected)', TG_OP;
            END;
            $$ LANGUAGE plpgsql
        """))
        conn.execute(text("DROP TRIGGER IF EXISTS holding_lines_insert_only ON raw.holding_lines"))
        conn.execute(text("""
            CREATE TRIGGER holding_lines_insert_only
            BEFORE UPDATE OR DELETE ON raw.holding_lines
            FOR EACH ROW EXECUTE FUNCTION raw.reject_holding_line_change()
        """))
    print("All tables and schemas created")
    engine.dispose()


if __name__ == "__main__":
    main()