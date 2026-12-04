"""Back up a PostgreSQL snapshot together with the model keys it references."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID

import psycopg

from .workspace_models import _read_key


FORMAT = "orchpact-backup-v1"


def _write(path, contents):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(contents)
        stream.flush()
        os.fsync(stream.fileno())


def _pg(*args):
    result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    if result.returncode:
        raise ValueError(f"{args[0]} failed with exit status {result.returncode}. Check credentials and client compatibility.")


def _metadata(directory):
    dump = directory / "database.dump"
    if dump.is_symlink() or not dump.is_file() or dump.stat().st_size == 0:
        raise ValueError("The database archive is missing or invalid.")
    with dump.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    keys = {}
    for path in sorted((directory / "model-secrets").iterdir()):
        if str(UUID(path.name)) != path.name:
            raise ValueError("The backup contains an unexpected model key filename.")
        keys[path.name] = hashlib.sha256(_read_key(path).encode("ascii")).hexdigest()
    return {"format": FORMAT, "database_sha256": checksum, "model_keys": keys}


def backup(directory, secrets):
    directory = directory.resolve()
    secrets = secrets.resolve()
    if directory.is_relative_to(secrets) or secrets.is_relative_to(directory):
        raise ValueError("The backup and live model key directories must be separate.")
    directory.mkdir(mode=0o700)
    keys = directory / "model-secrets"
    keys.mkdir(mode=0o700)
    dump = directory / "database.dump"
    _write(dump, b"")
    # Model keys are immutable and written before their version commits. Use the
    # same database snapshot for both the referenced key list and pg_dump.
    with psycopg.connect() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
        for key_id, in conn.execute("SELECT DISTINCT key_id FROM orchpact_text_models WHERE key_id IS NOT NULL"):
            name = str(key_id)
            _write(keys / name, _read_key(secrets / name).encode("ascii"))
        _pg("pg_dump", "--no-password", "--format=custom", f"--snapshot={snapshot}", f"--file={dump}")
    metadata = _metadata(directory)
    _write(directory / "manifest.json", (json.dumps(metadata, indent=2) + "\n").encode("utf-8"))
    return len(metadata["model_keys"])


def restore(directory, secrets):
    directory = directory.resolve()
    secrets = secrets.resolve()
    if secrets.is_relative_to(directory) or directory.is_relative_to(secrets):
        raise ValueError("The restore and backup key directories must be separate.")
    metadata = _metadata(directory)
    if metadata != json.loads((directory / "manifest.json").read_text(encoding="utf-8")):
        raise ValueError("The database archive and model keys do not match the backup manifest.")

    # Serialize recovery operators and refuse to replace an initialized database.
    with psycopg.connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(74835066181836)")
        occupied, = conn.execute("""
            SELECT EXISTS (SELECT 1 FROM pg_namespace
                            WHERE nspname NOT IN ('public', 'pg_catalog', 'information_schema')
                              AND nspname NOT LIKE 'pg\\_%')
                OR EXISTS (SELECT 1 FROM pg_class WHERE relnamespace = to_regnamespace('public'))
                OR EXISTS (SELECT 1 FROM pg_proc WHERE pronamespace = to_regnamespace('public'))
                OR EXISTS (SELECT 1 FROM pg_type WHERE typnamespace = to_regnamespace('public'))
        """).fetchone()
        if occupied:
            raise ValueError("Restore requires a new, empty PostgreSQL database.")
        secrets.mkdir(mode=0o700)
        for name in metadata["model_keys"]:
            _write(secrets / name, _read_key(directory / "model-secrets" / name).encode("ascii"))
        # Retain the matching private key directory if the restore status is
        # uncertain. The operator can inspect the target before retrying.
        _pg("pg_restore", "--no-password", "--single-transaction", "--exit-on-error", "--no-owner", "--no-acl",
            "--dbname=", str(directory / "database.dump"))
    return len(metadata["model_keys"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("backup", "restore"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--model-secrets", type=Path, required=True)
    options = parser.parse_args(argv)
    if not (os.getenv("PGSERVICE") or os.getenv("PGDATABASE")):
        parser.error("set PGSERVICE or PGDATABASE explicitly for the selected PostgreSQL database")
    try:
        operation = backup if options.operation == "backup" else restore
        count = operation(options.directory, options.model_secrets)
    except (OSError, ValueError) as error:
        print(f"{options.operation}: {error}", file=sys.stderr)
        return 1
    except psycopg.Error as error:
        print(f"{options.operation}: PostgreSQL operation failed ({error.sqlstate or type(error).__name__}).",
              file=sys.stderr)
        return 1
    print(f"{options.operation} complete ({count} model key files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
