"""Child process: print the staging Postgres database name and nothing else.

Run only by ops.db.database_name_from_railway() as `python scripts/ops/railway_dbname.py`, with an
allowlisted environment (no database password of any kind). It makes the same pinned Railway read
that ops.db.resolve() makes for the owner credential, keeps only PGDATABASE and writes that value
as one line to stdout. Every other variable stays inside this short-lived process. Any failure
exits non-zero with no output; the parent never prints what a child wrote.
"""
from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    try:
        import generate_staging_state as state

        state.staging_environment()
        variables = state.service_variables(state.POSTGRES)
        name = variables.get("PGDATABASE") if isinstance(variables, dict) else None
        if isinstance(variables, dict):
            variables.clear()
    except BaseException:  # noqa: BLE001 - nothing about the failure may leave this process
        return 3
    if not isinstance(name, str):
        return 4
    sys.stdout.write(name + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
