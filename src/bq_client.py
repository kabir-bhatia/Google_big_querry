"""
Shared BigQuery access layer.

Two responsibilities, both of which exist to keep the analysis reproducible on a
machine that is not mine:

1. AUTHENTICATION VIA APPLICATION DEFAULT CREDENTIALS ONLY.
   No service-account key files, no GOOGLE_APPLICATION_CREDENTIALS path
   juggling, nothing secret committed to the repo. If ADC is missing or the
   quota project is unset, this module fails with the exact gcloud command that
   fixes it rather than a stack trace from three libraries down.

2. QUERY -> PARQUET CACHING.
   Every query runs against BigQuery exactly once and is cached to
   data/cache/<name>.parquet. Re-running the analysis costs zero bytes scanned
   and works offline. Pass refresh=True (or --refresh on the command line) to
   invalidate.

All datetime columns are normalised to UTC on load, so pandas aggregation lines
up exactly with the DATE(ts, "UTC") grain used throughout the SQL layer.
"""

from __future__ import annotations

import _wmi_guard  # noqa: F401  MUST precede all third-party imports; see module docstring

import argparse
import sys
from pathlib import Path
from typing import Optional

import pandas as pd
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "config.yaml"


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
def load_config(path: Path = CONFIG_PATH) -> dict:
    """Load config.yaml. Single source of truth for project id, dataset and the
    pinned analysis date — nothing is hard-coded in two places."""
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


CONFIG = load_config()
PROJECT_ID = CONFIG["project"]["gcp_project_id"]
DATASET = CONFIG["project"]["target_dataset"]
FQ_DATASET = f"{PROJECT_ID}.{DATASET}"
CACHE_DIR = PROJECT_ROOT / CONFIG["paths"]["cache_dir"]


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
_ADC_HELP = f"""
Application Default Credentials are not usable.

Run these two commands, then retry:

    gcloud auth application-default login
    gcloud auth application-default set-quota-project {PROJECT_ID}

This project deliberately supports ADC only. It never reads a service-account
key file, so there is no credentials path to configure.
""".strip()


def get_client():
    """Return an authenticated BigQuery client using ADC.

    Imported lazily so that `--help` and cache-only runs work without the
    google-cloud libraries installed.
    """
    try:
        import google.auth
        from google.auth.exceptions import DefaultCredentialsError
        from google.cloud import bigquery
    except ImportError as exc:  # pragma: no cover
        raise SystemExit(
            f"Missing dependency: {exc.name}. Install with:\n"
            f"    python -m pip install -r requirements.txt"
        ) from exc

    scopes = ["https://www.googleapis.com/auth/cloud-platform"]

    # Load the well-known ADC file directly rather than calling
    # google.auth.default().
    #
    # default() -> _get_gcloud_sdk_credentials() calls _cloud_sdk.get_project_id(),
    # which SHELLS OUT to `gcloud config config-helper` whenever the ADC file has
    # no project_id field -- which authorized_user files never do. That
    # subprocess is slow at best, and on a host with an unresponsive WMI service
    # it hangs indefinitely, because the child gcloud process is itself Python
    # and hits platform.system() without the guard applied at the top of this
    # module.
    #
    # We never need google.auth to *discover* a project: config.yaml is the
    # single source of truth for that. Reading the same ADC file directly is
    # therefore strictly better here -- identical credentials, no subprocess,
    # and still no key file or GOOGLE_APPLICATION_CREDENTIALS anywhere.
    try:
        from google.auth import _cloud_sdk

        adc_path = Path(_cloud_sdk.get_application_default_credentials_path())
        if adc_path.is_file():
            credentials, _ = google.auth.load_credentials_from_file(
                str(adc_path), scopes=scopes
            )
        else:
            # No ADC file (e.g. running on GCE/Cloud Run): fall back to the
            # standard resolution chain, which does not shell out there.
            credentials, _ = google.auth.default(scopes=scopes)
    except DefaultCredentialsError as exc:
        raise SystemExit(f"{_ADC_HELP}\n\nUnderlying error: {exc}") from exc

    # config.yaml wins on project; ADC resolution stays independent of it.
    return bigquery.Client(credentials=credentials, project=PROJECT_ID)


# ---------------------------------------------------------------------------
# UTC normalisation
# ---------------------------------------------------------------------------
def sanitise_dtypes(df: pd.DataFrame) -> pd.DataFrame:
    """Replace BigQuery extension dtypes with plain pandas/numpy ones.

    BigQuery DATE and TIME columns arrive as db-dtypes extension types
    ('dbdate', 'dbtime'). Those survive a Parquet round-trip as extension
    METADATA, so reading the cache back explodes with

        TypeError: data type 'dbdate' not understood

    on any interpreter where db_dtypes has not been imported first. Converting
    up front makes each cache file self-describing: it can be read by plain
    pandas + pyarrow, with no dependency on the BigQuery client stack at all.

    DATE becomes datetime64[ns], which normalise_utc then localises to UTC
    midnight -- semantically exactly what a *_date_utc column already means.
    """
    for col in df.columns:
        dtype_name = str(df[col].dtype)
        if dtype_name == "dbdate":
            df[col] = pd.to_datetime(df[col].astype("datetime64[ns]"))
        elif dtype_name == "dbtime":
            df[col] = df[col].astype(str)
    return df


def normalise_utc(df: pd.DataFrame) -> pd.DataFrame:
    """Force every datetime column to tz-aware UTC.

    BigQuery TIMESTAMPs arrive tz-aware, but a Parquet round-trip or a DATE
    column can land naive. Any naive column is *localised* to UTC (not
    converted) because the SQL layer already emitted it in UTC — converting
    would shift it by the local offset and silently break daily aggregates.
    """
    for col in df.columns:
        if pd.api.types.is_datetime64_any_dtype(df[col]):
            if df[col].dt.tz is None:
                df[col] = df[col].dt.tz_localize("UTC")
            else:
                df[col] = df[col].dt.tz_convert("UTC")
    return df


# ---------------------------------------------------------------------------
# Cached query
# ---------------------------------------------------------------------------
def query_cached(sql: str, name: str, refresh: bool = False) -> pd.DataFrame:
    """Run `sql` and cache the result as data/cache/<name>.parquet.

    On a cache hit no BigQuery job is created at all, so repeated analysis runs
    are free and work without network access.
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = CACHE_DIR / f"{name}.parquet"

    if cache_path.exists() and not refresh:
        try:
            df = pd.read_parquet(cache_path)
        except TypeError as exc:
            # A cache file written before dtype sanitisation carries db-dtypes
            # extension metadata. Rather than fail, drop it and re-query.
            print(f"[cache] {name}: stale format ({exc}); re-querying")
            cache_path.unlink(missing_ok=True)
        else:
            print(f"[cache] {name}: {len(df):,} rows (from {cache_path.name})")
            return normalise_utc(sanitise_dtypes(df))

    print(f"[query] {name}: running against BigQuery ...")
    client = get_client()
    job = client.query(sql)
    df = job.to_dataframe()

    scanned_mb = (job.total_bytes_processed or 0) / 1024**2
    print(f"[query] {name}: {len(df):,} rows, {scanned_mb:,.1f} MB scanned")

    # Sanitise BEFORE writing so the cache never carries db-dtypes metadata.
    df = normalise_utc(sanitise_dtypes(df))
    df.to_parquet(cache_path, index=False)
    return df


def add_refresh_arg(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Standard --refresh flag, shared by the phase scripts."""
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Ignore the Parquet cache and re-query BigQuery.",
    )
    return parser


# ---------------------------------------------------------------------------
# Self-test: python src/bq_client.py
# ---------------------------------------------------------------------------
def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="Verify BigQuery ADC connectivity.")
    add_refresh_arg(parser)
    args = parser.parse_args(argv)

    print(f"config      : {CONFIG_PATH}")
    print(f"project     : {PROJECT_ID}")
    print(f"dataset     : {FQ_DATASET}")
    print(f"analysis ts : {CONFIG['analysis']['analysis_date_utc']}")
    print()

    from google.auth import _cloud_sdk

    adc_path = _cloud_sdk.get_application_default_credentials_path()
    print(f"ADC file    : {adc_path}")
    print(f"ADC present : {Path(adc_path).is_file()}")
    print()

    df = query_cached(
        f"""
        SELECT table_name, table_type
        FROM `{FQ_DATASET}`.INFORMATION_SCHEMA.TABLES
        ORDER BY table_name
        """,
        name="_connectivity_check",
        refresh=args.refresh,
    )
    print()
    print(df.to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
