import logging
from typing import Iterator
import os
import pandas as pd
import glob
from lxml import etree
from pathlib import Path
from dotenv import load_dotenv
load_dotenv()

logger = logging.getLogger(__name__)

# Data had to be chunked to prevent memory crashes or freezes
PROJECT_ROOT = Path(__file__).resolve().parents[2]
FI_DATA_PATH = Path(os.getenv("FI_DATA_PATH", str(PROJECT_ROOT / "xml_files")))
if not FI_DATA_PATH.is_absolute():
    FI_DATA_PATH = PROJECT_ROOT / FI_DATA_PATH
OUTPUT_CSV = str(PROJECT_ROOT / "swedish_funds_complete.csv")
CHUNKSIZE = 100_000

def parse_fi_holdings(xml_file: str) -> pd.DataFrame:
    holdings = []
    try:
        tree = etree.parse(xml_file)
        root = tree.getroot()
        ns = {'fi': 'http://schemas.fi.se/publika/vardepappersfonder/20200331'}
        
        fund_name = root.xpath('.//fi:Fond_namn/text()', namespaces=ns)
        fund_isin = root.xpath('.//fi:Fond_ISIN-kod/text()', namespaces=ns)
        fund_institute_no = root.xpath('.//fi:Fond_institutnummer/text()', namespaces=ns)
        quarter_end = root.xpath('.//fi:Kvartalsslut/text()', namespaces=ns)
        fund_net_assets = root.xpath('.//fi:Fondförmögenhet/text()', namespaces=ns)
        
        if not fund_name:
            return pd.DataFrame()
        def safe_xpath(element, xpath_expr):
            res = element.xpath(xpath_expr, namespaces=ns)
            return res[0] if res else ''
        
        for line_no, inst in enumerate(root.xpath('.//fi:FinansielltInstrument', namespaces=ns), start=1):
            holdings.append({
                'quarter': Path(xml_file).parent.parent.name,
                'fund_name': fund_name[0],
                'fund_isin': fund_isin[0] if fund_isin else '',
                'fund_institutnummer': fund_institute_no[0].strip() if fund_institute_no else '',
                'quarter_end': quarter_end[0] if quarter_end else '',
                # Position of the line in the FI file; with fund and quarter it identifies the line.
                'line_no': line_no,
                'fund_aum_sek': float(fund_net_assets[0]) if fund_net_assets else None,
                'asset_class': safe_xpath(inst, 'fi:Tillgångsslag_enligt_LVF_5_kap/text()'),
                'isin': safe_xpath(inst, 'fi:ISIN-kod_instrument/text()'),
                'name': safe_xpath(inst, 'fi:Instrumentnamn/text()'),
                'country': safe_xpath(inst, 'fi:Landkod_Emittent/text()'),
                'currency': safe_xpath(inst, 'fi:Valuta/text()'),
                'shares': float(safe_xpath(inst, 'fi:Antal/text()') or 0),
                'market_value_sek': float(safe_xpath(inst, 'fi:Marknadsvärde_instrument/text()') or 0),
                'weight_pct': float(safe_xpath(inst, 'fi:Andel_av_fondförmögenhet_instrument/text()') or 0)
            })
    except Exception as e:
        logger.error(f"Error parsing {xml_file}: {e}")
        return pd.DataFrame()
    
    return pd.DataFrame(holdings)

def extract_holdings() -> Iterator[pd.DataFrame]:
    xml_files = glob.glob(f"{FI_DATA_PATH}/**/*.xml", recursive=True)
    logger.info(f"Found {len(xml_files)} FI XML files")

    out_path = Path(OUTPUT_CSV)
    if out_path.exists():
        out_path.unlink()

    batch_dfs = []
    wrote_header = False
    total_rows = 0
    batch_size = 500

    for idx, xml_file in enumerate(xml_files, start=1):
        df = parse_fi_holdings(xml_file)
        if not df.empty:
            batch_dfs.append(df)

        if idx % batch_size == 0 or idx == len(xml_files):
            if batch_dfs:
                batch_df = pd.concat(batch_dfs, ignore_index=True)
                batch_df.to_csv(
                    out_path,
                    mode="a",
                    header=not wrote_header,
                    index=False,
                )
                wrote_header = True
                total_rows += len(batch_df)
                batch_dfs.clear()
                del batch_df

    if total_rows > 0 and out_path.exists():
        logger.info(f"Saved {total_rows:,} holdings to {OUTPUT_CSV}")
        for chunk in pd.read_csv(out_path, chunksize=CHUNKSIZE):
            yield chunk
    else:
        logger.warning("No holdings extracted")


if __name__ == "__main__":
    chunks = list(extract_holdings())
    total_rows = sum(len(chunk) for chunk in chunks)
    print(f"Extracted {total_rows:,} holdings in {len(chunks)} chunks")


extract_data = extract_holdings
