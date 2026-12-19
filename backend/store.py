# Solar_Clerk/backend/store.py
# python -m backend.store          (offline self-check, file backend, temp dir)
"""Solar Clerk evidence, import and AI-budget operations (ROADMAP.md section 5).

Two backends behind one surface, switched by ``STORE_BACKEND``:

    file    default; a single JSON document at ``.local_data/store.json`` and staged
            images under ``.local_data/imports/``. Nothing here can dirty the public
            repo: the directory ignores itself, so local runs never add files to git.
    dynamo  the single table ``DYNAMO_TABLE`` (``pk``/``sk``, TTL attribute
            ``expires_at``) and the private bucket ``IMPORT_BUCKET`` under ``imports/``.
            The older ``TABLE_NAME`` and ``DATA_BUCKET`` names are still read.

boto3 is imported inside the dynamo branches only: this module imports on a plain
laptop with no AWS packages installed, and the file backend never touches the SDK.
A caller that already holds a ``boto3.Session`` (a deploy script running under a
named profile) passes it as ``session``; without it the store builds its clients from
boto3's default session, which knows nothing about that profile.

Operations, exactly the section 5 set:
    append_evidence   conditional ``EV#<idempotency UUID>`` append-once write under
                      ``SESSION#<uuid>``; a duplicate key keeps the first receipt. The
                      write, not only the read, is capped: one session reserves at
                      most ``EVIDENCE_WRITES_MAX`` receipts in the TTL window, and a
                      session invented by a stranger cannot append without limit.
    list_evidence     sorted read of one session's receipts, expiry filtered in code.
    create_import     ``IMP#<import_id>`` session item plus the ``IMPORT#<id>/OWNER``
                      pointer, 60 s processing deadline, 15 min TTL, sanitized rows
                      stored directly (never source text, bytes or a second object).
    claim_import      conditional claim of an unexpired PENDING job before any AI
                      spend; expired or late jobs are refused, never promoted.
    finish_import     persist REVIEW_REQUIRED rows or the refusal reason, once.
    stage/load/delete image in S3 or the local temp directory; deletion is immediate.
    reserve_ai_quota  conditional daily plus lifetime reservation, fails closed.

Finite numbers are converted to ``Decimal`` before they reach DynamoDB; floats never
do. ``None`` in a nullable field stays ``None`` rather than becoming a zero.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from backend.contract import ERROR_CODES, IMPORT_MAX_ROWS

STORE_SCHEMA = 1
BACKENDS = ("file", "dynamo")

EVIDENCE_TTL_S = 7 * 24 * 3600        # section 5 evidence TTL policy
IMPORT_TTL_S = 15 * 60                # import job row
IMPORT_DEADLINE_S = 60                # processing deadline from creation
QUOTA_TTL_S = 2 * 24 * 3600           # per-day counter outlives its day
EVIDENCE_QUERY_LIMIT = 20             # capped query, sufficient by design
EVIDENCE_WRITES_MAX = 24              # receipts one session may save per TTL window
EVIDENCE_COUNTER_SK = "EVIDENCE#COUNT"  # the session's reserved write units
REVIEW_ROWS_MAX_BYTES = 2048          # compact UTF-8 JSON of the review rows
MAX_SKEW_S = 0

IMPORT_STATUSES = ("PENDING", "PROCESSING", "REVIEW_REQUIRED", "REFUSED")
TERMINAL_STATUSES = ("REVIEW_REQUIRED", "REFUSED")

_IMPORT_ID_RE = re.compile(r"^imp_[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
IMAGE_SUFFIXES = {"image/png": "png", "image/jpeg": "jpg"}

EVIDENCE_FIELDS = ("record_id", "recorded_at", "run_id", "weather", "telemetry",
                   "model_rev", "action_code")
SUMMARY_FIELDS = ("window_date", "residual_kwh", "target_pct", "net_wash_inr")


_LOG = logging.getLogger("solar_clerk.store")


def aws_error_detail(operation: str, error: Exception) -> str:
    """Operation, AWS error code and a one-line message.

    A botocore ``ClientError`` carries a typed code and message; anything else (missing
    credentials, a refused connection) is named by its exception class. The detail is
    one line and bounded, and it never carries a request body or a key.
    """
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        code = response.get("Error", {}).get("Code")
        message = response.get("Error", {}).get("Message")
    else:
        code, message = None, None
    if not code:
        code, message = type(error).__name__, str(error)
    detail = " ".join(str(message or "").split())[:200]
    return str(operation) + " " + str(code) + (": " + detail if detail else "")


def store_failure(message: str, operation: str, error: Exception,
                  code: str = "UNAVAILABLE") -> StoreError:
    """Log the operation and the AWS code, and return a StoreError carrying both.

    A bare "Store write failed" costs a deploy round trip, because the only place the
    real cause ever appeared was the swallowed exception.
    """
    detail = aws_error_detail(operation, error)
    _LOG.error("%s: %s", message.rstrip("."), detail)
    return StoreError(code, message.rstrip(".") + " (" + detail + ").")


class StoreError(Exception):
    """A store failure carrying a contract error code; the message is safe to log."""

    def __init__(self, code, message):
        if code not in ERROR_CODES:
            raise ValueError(f"unknown contract error code: {code!r}")
        super().__init__(message)
        self.code = code
        self.message = message

    def to_envelope(self):
        return {"v": 1, "error": {"code": self.code, "field": None,
                                  "message": self.message}}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def rfc3339(when: datetime) -> str:
    from backend.weather import format_rfc3339

    return format_rfc3339(when)


def _finite(value):
    """Return a finite float or ``None``; booleans are not numbers here."""
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def to_dynamo(value):
    """Recursively convert finite numbers to ``Decimal``; ``None`` and str pass."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise StoreError("BAD_REQUEST", "Non-finite number cannot be stored.")
        return Decimal(repr(value))
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, dict):
        return {str(key): to_dynamo(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_dynamo(item) for item in value]
    return value


def from_dynamo(value):
    """Inverse of :func:`to_dynamo` for JSON-shaped output."""
    if isinstance(value, Decimal):
        as_float = float(value)
        return int(as_float) if as_float.is_integer() and value == value.to_integral() else as_float
    if isinstance(value, dict):
        return {str(key): from_dynamo(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [from_dynamo(item) for item in value]
    return value


def require_uuid(value, field):
    """Session capability and idempotency keys are UUIDs, nothing else."""
    if not isinstance(value, str) or len(value) != 36:
        raise StoreError("BAD_REQUEST", f"{field} must be a UUID.")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError):
        raise StoreError("BAD_REQUEST", f"{field} must be a UUID.") from None
    return str(parsed)


def require_import_id(value):
    if not isinstance(value, str) or not _IMPORT_ID_RE.match(value):
        raise StoreError("BAD_REQUEST", "Expected an opaque imp_ identifier.")
    return value


def sanitize_rows(rows) -> list:
    """Keep only ``{date, energy_kwh}``: no source text, no extra keys, capped."""
    if rows is None:
        return []
    cleaned = []
    for index, row in enumerate(rows):
        if hasattr(row, "date") and hasattr(row, "energy_kwh"):
            day, energy = row.date, row.energy_kwh
        elif isinstance(row, dict):
            if set(row) - {"date", "energy_kwh"}:
                raise StoreError("BAD_REQUEST", "Review rows carry only date and energy.")
            day, energy = row.get("date"), row.get("energy_kwh")
        else:
            raise StoreError("BAD_REQUEST", "Review rows must be date/energy pairs.")
        if not isinstance(day, str) or not _DATE_RE.match(day):
            raise StoreError("BAD_REQUEST", f"Row {index} needs a YYYY-MM-DD date.")
        number = _finite(energy)
        if number is None or number < 0.0:
            raise StoreError("BAD_REQUEST", f"Row {index} needs non-negative energy.")
        cleaned.append({"date": day, "energy_kwh": round(number, 6)})
    if len(cleaned) > IMPORT_MAX_ROWS:
        raise StoreError("BAD_REQUEST", "At most 14 review rows are stored.")
    encoded = json.dumps(cleaned, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(encoded) >= REVIEW_ROWS_MAX_BYTES:
        raise StoreError("TOO_LARGE", "Review rows must stay under 2 KB encoded.")
    return cleaned


def evidence_record(record: dict, *, session_pk: str, key: str, recorded_at: datetime,
                    ttl_s: int = EVIDENCE_TTL_S) -> dict:
    """Build the section 5 evidence item; only allowlisted summary metrics survive."""
    summary = record.get("summary") or {}
    if not isinstance(summary, dict):
        raise StoreError("BAD_REQUEST", "summary must be an object.")
    clean_summary = {name: _finite(summary.get(name)) for name in SUMMARY_FIELDS}
    item = {
        "pk": session_pk,
        "sk": f"EV#{key}",
        "record_id": "ev_" + _digest(f"{session_pk}:{key}")[:12],
        "recorded_at": rfc3339(recorded_at),
        "run_id": str(record.get("run_id") or ""),
        "v": 1,
        "model_rev": str(record.get("model_rev") or ""),
        "weather": str(record.get("weather") or ""),
        "telemetry": str(record.get("telemetry") or ""),
        "action_code": str(record.get("action_code") or ""),
        "summary": clean_summary,
        "expires_at": int(recorded_at.timestamp()) + int(ttl_s),
    }
    digest = record.get("input_provenance_sha256")
    if isinstance(digest, str) and digest:
        item["input_provenance_sha256"] = digest
    return item


def _digest(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Claim:
    """Outcome of a worker's claim attempt on one import job."""

    claimed: bool
    status: str
    reason: str | None = None
    session_pk: str | None = None
    object_key: str | None = None
    expires_at: int = 0
    deadline_at: int = 0


# --------------------------------------------------------------------------- #
# File backend
# --------------------------------------------------------------------------- #


class _FileBackend:
    """One JSON document plus a self-ignoring directory; single-process demo scale."""

    name = "file"

    def __init__(self, local_dir=None):
        root = Path(local_dir or os.environ.get("STORE_LOCAL_DIR")
                    or Path(__file__).resolve().parents[1] / ".local_data")
        self.root = Path(root)
        self.path = self.root / "store.json"
        self.images = self.root / "imports"
        self.lock_path = self.root / "store.lock"
        self._ensure_root()

    def _ensure_root(self) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            ignore = self.root / ".gitignore"
            if not ignore.exists():
                # Local state never becomes a commit, even before .local_data/ is listed.
                ignore.write_text("*\n", encoding="utf-8")
        except OSError:
            # A path a file already occupies, a read-only parent, a full disk: the
            # caller gets the store's own UNAVAILABLE, so the 503 names the store
            # instead of the catch-all "The request could not be completed."
            raise StoreError("UNAVAILABLE", "Local store is unopenable.") from None

    @contextmanager
    def _locked(self, timeout_s: float = 5.0):
        deadline = time.monotonic() + timeout_s
        handle = None
        while True:
            try:
                handle = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                if time.monotonic() > deadline:
                    raise StoreError("UNAVAILABLE", "Local store is busy.") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            os.close(handle)
            try:
                os.unlink(self.lock_path)
            except FileNotFoundError:
                pass

    def _read_doc(self) -> dict:
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                doc = json.load(handle)
        except FileNotFoundError:
            return {"v": STORE_SCHEMA, "items": {}}
        except (OSError, ValueError):
            raise StoreError("UNAVAILABLE", "Local store is unreadable.") from None
        if not isinstance(doc, dict) or not isinstance(doc.get("items"), dict):
            raise StoreError("UNAVAILABLE", "Local store is malformed.")
        return doc

    def _write_doc(self, doc: dict) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise StoreError("UNAVAILABLE", "Local store is unopenable.") from None
        temp = self.path.with_suffix(".tmp")
        with temp.open("w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=False)
        os.replace(temp, self.path)

    def read(self, pk: str, sk: str):
        with self._locked():
            item = self._read_doc()["items"].get(pk, {}).get(sk)
        return None if item is None else dict(item)

    def put_new(self, item: dict) -> bool:
        with self._locked():
            doc = self._read_doc()
            bucket = doc["items"].setdefault(item["pk"], {})
            if item["sk"] in bucket:
                return False
            bucket[item["sk"]] = dict(item)
            self._write_doc(doc)
        return True

    def replace(self, item: dict, expect: dict) -> bool:
        with self._locked():
            doc = self._read_doc()
            current = doc["items"].get(item["pk"], {}).get(item["sk"])
            if current is None:
                return False
            for field, value in expect.items():
                if current.get(field) != value:
                    return False
            doc["items"][item["pk"]][item["sk"]] = dict(item)
            self._write_doc(doc)
        return True

    def query_prefix(self, pk: str, prefix: str) -> list:
        with self._locked():
            bucket = self._read_doc()["items"].get(pk, {})
        return [dict(value) for key, value in bucket.items() if key.startswith(prefix)]

    def delete(self, pk: str, sk: str) -> bool:
        with self._locked():
            doc = self._read_doc()
            bucket = doc["items"].get(pk, {})
            if sk not in bucket:
                return False
            bucket.pop(sk)
            if not bucket:
                doc["items"].pop(pk, None)
            self._write_doc(doc)
        return True

    def increment(self, pk: str, sk: str, limit: int, ttl_s: int) -> int | None:
        now = int(_utc_now().timestamp())
        with self._locked():
            doc = self._read_doc()
            item = doc["items"].setdefault(pk, {}).setdefault(sk, {"pk": pk, "sk": sk})
            used = int(item.get("used") or 0)
            if used >= int(limit):
                return None
            item["used"] = used + 1
            item["expires_at"] = now + int(ttl_s)
            self._write_doc(doc)
        return used + 1

    def put_image(self, key: str, data: bytes) -> None:
        path = self.images / key.split("/", 1)[-1] if "/" in key else self.images / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def get_image(self, key: str) -> bytes:
        path = self.images / key.split("/", 1)[-1] if "/" in key else self.images / key
        try:
            return path.read_bytes()
        except FileNotFoundError:
            raise StoreError("NOT_FOUND", "Staged image is missing.") from None

    def delete_image(self, key: str) -> bool:
        path = self.images / key.split("/", 1)[-1] if "/" in key else self.images / key
        try:
            path.unlink()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        try:
            path.parent.rmdir()
        except OSError:
            pass
        return True


# --------------------------------------------------------------------------- #
# DynamoDB + S3 backend
# --------------------------------------------------------------------------- #


class _DynamoBackend:
    """Single table plus private bucket; boto3 is imported inside these methods."""

    name = "dynamo"

    def __init__(self, table_name=None, bucket=None, region=None, session=None):
        # DYNAMO_TABLE and IMPORT_BUCKET are the live names the deploy script sets;
        # TABLE_NAME and DATA_BUCKET stay readable so a LocalStack session keeps working.
        self.table_name = (table_name or os.environ.get("DYNAMO_TABLE")
                           or os.environ.get("TABLE_NAME") or "")
        self.bucket = (bucket or os.environ.get("IMPORT_BUCKET")
                       or os.environ.get("DATA_BUCKET") or "")
        # Never a hardcoded region: the Lambda runtime sets AWS_REGION, a laptop may
        # export AWS_DEFAULT_REGION, and an unset chain is left to boto3.
        self.region = (region or os.environ.get("STORE_REGION")
                       or os.environ.get("AWS_REGION")
                       or os.environ.get("AWS_DEFAULT_REGION") or None)
        # The caller's session, when it has one. A script started with --profile must
        # pass it: boto3's default session resolves the environment's credentials, not
        # that profile, so a store without it writes as a different identity.
        self._session = session
        self._table = None
        self._s3 = None
        if not self.table_name:
            raise StoreError("UNAVAILABLE", "DYNAMO_TABLE is not configured.")

    def _op(self, operation, kind="table"):
        """The operation and its target, so a wrong name shows up in the error."""
        target = self.table_name if kind == "table" else self.bucket
        return operation + "(" + kind + "=" + (target or "?") + ")"

    def _client(self, service):
        if self._session is not None:
            return self._session.client(service, region_name=self.region)
        import boto3  # lazy: only the dynamo backend imports the SDK

        return boto3.client(service, region_name=self.region)

    def _table_resource(self):
        if self._table is None:
            if self._session is not None:
                resource = self._session.resource("dynamodb", region_name=self.region)
            else:
                import boto3  # lazy: only the dynamo backend imports the SDK

                resource = boto3.resource("dynamodb", region_name=self.region)
            self._table = resource.Table(self.table_name)
        return self._table

    def _s3_client(self):
        if self._s3 is None:
            self._s3 = self._client("s3")
        return self._s3

    @staticmethod
    def _conditional_failed(error) -> bool:
        return getattr(error, "response", {}).get("Error", {}).get("Code") == (
            "ConditionalCheckFailedException"
        )

    def read(self, pk: str, sk: str):
        try:
            response = self._table_resource().get_item(Key={"pk": pk, "sk": sk},
                                                       ConsistentRead=True)
        except Exception as error:
            raise store_failure("Store read failed.", self._op("dynamodb.GetItem"),
                                error) from None
        item = response.get("Item")
        return None if not item else from_dynamo(item)

    def put_new(self, item: dict) -> bool:
        try:
            self._table_resource().put_item(
                Item=to_dynamo(item),
                ConditionExpression="attribute_not_exists(sk)",
            )
        except Exception as error:
            if self._conditional_failed(error):
                return False
            raise store_failure("Store write failed.", self._op("dynamodb.PutItem"),
                                error) from None
        return True

    def replace(self, item: dict, expect: dict) -> bool:
        names = {f"#f{index}": field for index, field in enumerate(expect)}
        values = {f":v{index}": to_dynamo(value) for index, value in enumerate(expect.values())}
        condition = "attribute_exists(sk) AND " + " AND ".join(
            f"{name} = :v{index}" for index, name in enumerate(names)
        )
        try:
            self._table_resource().put_item(
                Item=to_dynamo(item),
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except Exception as error:
            if self._conditional_failed(error):
                return False
            raise store_failure("Store write failed.", self._op("dynamodb.PutItem"),
                                error) from None
        return True

    def query_prefix(self, pk: str, prefix: str) -> list:
        from boto3.dynamodb.conditions import Key  # lazy

        try:
            response = self._table_resource().query(
                KeyConditionExpression=Key("pk").eq(pk) & Key("sk").begins_with(prefix),
                Limit=EVIDENCE_QUERY_LIMIT,
            )
        except Exception as error:
            raise store_failure("Store query failed.", self._op("dynamodb.Query"),
                                error) from None
        return [from_dynamo(item) for item in response.get("Items", [])]

    def delete(self, pk: str, sk: str) -> bool:
        try:
            self._table_resource().delete_item(Key={"pk": pk, "sk": sk})
        except Exception as error:
            raise store_failure("Store delete failed.", self._op("dynamodb.DeleteItem"),
                                error) from None
        return True

    def increment(self, pk: str, sk: str, limit: int, ttl_s: int) -> int | None:
        now = int(_utc_now().timestamp())
        try:
            response = self._table_resource().update_item(
                Key={"pk": pk, "sk": sk},
                UpdateExpression="SET #u = if_not_exists(#u, :zero) + :one, expires_at = :ttl",
                ConditionExpression="attribute_not_exists(#u) OR #u < :limit",
                ExpressionAttributeNames={"#u": "used"},
                ExpressionAttributeValues={
                    ":zero": Decimal(0), ":one": Decimal(1),
                    ":limit": Decimal(int(limit)), ":ttl": Decimal(now + int(ttl_s)),
                },
                ReturnValues="UPDATED_NEW",
            )
        except Exception as error:
            if self._conditional_failed(error):
                return None
            raise store_failure("Quota reservation failed.", self._op("dynamodb.UpdateItem"),
                                error) from None
        return int(from_dynamo(response.get("Attributes", {}).get("used", 0)))

    def put_image(self, key: str, data: bytes) -> None:
        if not self.bucket:
            raise StoreError("UNAVAILABLE", "IMPORT_BUCKET is not configured.")
        mime = "image/png" if key.endswith(".png") else "image/jpeg"
        try:
            self._s3_client().put_object(
                Bucket=self.bucket, Key=key, Body=data, ContentType=mime,
                ServerSideEncryption="AES256",
            )
        except Exception as error:
            raise store_failure("Image staging failed.",
                                self._op("s3.PutObject", "bucket"), error) from None

    def get_image(self, key: str) -> bytes:
        if not self.bucket:
            raise StoreError("UNAVAILABLE", "IMPORT_BUCKET is not configured.")
        try:
            response = self._s3_client().get_object(Bucket=self.bucket, Key=key)
            return response["Body"].read()
        except Exception as error:
            raise store_failure("Staged image is missing.",
                                self._op("s3.GetObject", "bucket"), error,
                                code="NOT_FOUND") from None

    def delete_image(self, key: str) -> bool:
        if not self.bucket:
            return False
        try:
            self._s3_client().delete_object(Bucket=self.bucket, Key=key)
        except Exception:
            return False
        return True


# --------------------------------------------------------------------------- #
# The facade
# --------------------------------------------------------------------------- #


class Store:
    """Section 5 operations over the configured backend."""

    def __init__(self, backend=None, *, local_dir=None, table_name=None, bucket=None,
                 region=None, session=None, clock=None):
        name = (backend or os.environ.get("STORE_BACKEND") or "file").strip().lower()
        if name not in BACKENDS:
            raise StoreError("BAD_REQUEST", "STORE_BACKEND must be file or dynamo.")
        self.backend = name
        self._clock = clock or _utc_now
        if name == "file":
            self._impl = _FileBackend(local_dir=local_dir)
        else:
            self._impl = _DynamoBackend(table_name=table_name, bucket=bucket, region=region,
                                        session=session)

    # -- time ------------------------------------------------------------- #

    def _now(self) -> datetime:
        now = self._clock()
        return now if now.tzinfo else now.replace(tzinfo=timezone.utc)

    def _now_epoch(self) -> int:
        return int(self._now().timestamp())

    # -- evidence ---------------------------------------------------------- #

    def append_evidence(self, session_id: str, idempotency_key: str, record: dict,
                        *, ttl_s: int = EVIDENCE_TTL_S) -> dict:
        """Conditional append-once write; a repeated key keeps the first receipt.

        The write is capped per session as well as the read. The session is a bearer
        capability anyone can invent, so without a cap a stranger appends one item
        per request for as long as they keep asking; with it, a session holds at most
        ``EVIDENCE_WRITES_MAX`` receipts in its TTL window and the next write is
        refused with the contract's LIMIT code. The unit is reserved before the write
        and given back when the write turns out to be a duplicate, so a repeated key
        costs nothing.
        """
        session_pk = f"SESSION#{require_uuid(session_id, 'X-Solar-Session')}"
        key = require_uuid(idempotency_key, "Idempotency-Key")
        first = self._impl.read(session_pk, f"EV#{key}")
        if first:
            return {"created": False, "record_id": first.get("record_id"),
                    "run_id": first.get("run_id")}
        if self._impl.increment(session_pk, EVIDENCE_COUNTER_SK, EVIDENCE_WRITES_MAX,
                                ttl_s) is None:
            raise StoreError("LIMIT", "This session has saved the maximum of "
                             + str(EVIDENCE_WRITES_MAX) + " receipts for today.")
        item = evidence_record(record, session_pk=session_pk, key=key,
                               recorded_at=self._now(), ttl_s=ttl_s)
        if self._impl.put_new(item):
            return {"created": True, "record_id": item["record_id"], "run_id": item["run_id"]}
        self._refund(session_pk, EVIDENCE_COUNTER_SK)
        existing = self._impl.read(session_pk, f"EV#{key}") or item
        return {"created": False, "record_id": existing.get("record_id"),
                "run_id": existing.get("run_id")}

    def list_evidence(self, session_id: str, *, limit: int = EVIDENCE_QUERY_LIMIT) -> list:
        """One session's receipts, newest first, expired items filtered out in code."""
        session_pk = f"SESSION#{require_uuid(session_id, 'X-Solar-Session')}"
        now = self._now_epoch()
        items = [
            item for item in self._impl.query_prefix(session_pk, "EV#")
            if int(item.get("expires_at") or 0) > now
        ]
        items.sort(key=lambda item: str(item.get("recorded_at") or ""), reverse=True)
        return [{field: item.get(field) for field in EVIDENCE_FIELDS}
                for item in items[:max(1, int(limit))]]

    # -- imports ----------------------------------------------------------- #

    def create_import(self, session_id: str, import_id: str, *, object_key: str,
                      mime: str, byte_size: int, ttl_s: int = IMPORT_TTL_S,
                      deadline_s: int = IMPORT_DEADLINE_S) -> dict:
        """Create the pending job and the owner pointer; only the creator stages.

        A repeated idempotency key in the same session returns the existing job
        unchanged (the frozen 202 body), so there is no second upload or execution.
        """
        session_pk = f"SESSION#{require_uuid(session_id, 'X-Solar-Session')}"
        import_id = require_import_id(import_id)
        now = self._now_epoch()
        suffix = IMAGE_SUFFIXES.get(mime, "png")
        expected_key = object_key or f"imports/{import_id}/input.{suffix}"
        item = {
            "pk": session_pk,
            "sk": f"IMP#{import_id}",
            "import_id": import_id,
            "status": "PENDING",
            "reason": None,
            "rows": [],
            "v": 1,
            "mime": mime,
            "byte_size": int(byte_size),
            "object_key": expected_key,
            "created_at": now,
            "processing_deadline": now + int(deadline_s),
            "expires_at": now + int(ttl_s),
        }
        if not self._impl.put_new(item):
            existing = self._impl.read(session_pk, f"IMP#{import_id}") or item
            return {"created": False, "import_id": import_id,
                    "status": existing.get("status", "PENDING")}
        pointer = {"pk": f"IMPORT#{import_id}", "sk": "OWNER", "owner": session_pk,
                   "import_id": import_id, "expires_at": item["expires_at"]}
        if not self._impl.put_new(pointer):
            current = self._impl.read(f"IMPORT#{import_id}", "OWNER") or {}
            if current.get("owner") != session_pk:
                # Another session owns this ID: drop our pending row, stay generic.
                self._impl.delete(session_pk, f"IMP#{import_id}")
                raise StoreError("NOT_FOUND", "Import not found.")
        return {"created": True, "import_id": import_id, "status": "PENDING"}

    def claim_import(self, import_id: str, object_key: str) -> Claim:
        """Conditionally claim an unexpired PENDING job before any AI spend."""
        import_id = require_import_id(import_id)
        pointer = self._impl.read(f"IMPORT#{import_id}", "OWNER")
        if not pointer:
            raise StoreError("NOT_FOUND", "Import not found.")
        session_pk = str(pointer.get("owner") or "")
        item = self._impl.read(session_pk, f"IMP#{import_id}")
        if not item:
            raise StoreError("NOT_FOUND", "Import not found.")
        now = self._now_epoch()
        status = str(item.get("status") or "PENDING")
        deadline = int(item.get("processing_deadline") or 0)
        expires = int(item.get("expires_at") or 0)
        if status in TERMINAL_STATUSES:
            return Claim(False, status, item.get("reason"), session_pk,
                         item.get("object_key"), expires, deadline)
        if now >= expires or now >= deadline:
            # A late or expired job is refused, never promoted to ready.
            self._finish(item, "REFUSED", "TIMEOUT", [])
            return Claim(False, "REFUSED", "TIMEOUT", session_pk,
                         item.get("object_key"), expires, deadline)
        expected_key = item.get("object_key")
        if object_key and expected_key and object_key != expected_key:
            raise StoreError("NOT_FOUND", "Import object does not match the job.")
        claimed = dict(item, status="PROCESSING", claimed_at=now)
        if not self._impl.replace(claimed, {"status": "PENDING"}):
            current = self._impl.read(session_pk, f"IMP#{import_id}") or item
            return Claim(False, str(current.get("status") or "REFUSED"),
                         current.get("reason"), session_pk, current.get("object_key"),
                         expires, deadline)
        return Claim(True, "PROCESSING", None, session_pk, expected_key, expires, deadline)

    def _finish(self, item: dict, status: str, reason, rows) -> bool:
        if status not in TERMINAL_STATUSES:
            raise StoreError("BAD_REQUEST", "Unknown import status.")
        clean_rows = sanitize_rows(rows) if status == "REVIEW_REQUIRED" else []
        if status == "REVIEW_REQUIRED" and not clean_rows:
            raise StoreError("BAD_REQUEST", "A ready import needs review rows.")
        updated = dict(item, status=status, reason=reason if status == "REFUSED" else None,
                       rows=clean_rows, finished_at=self._now_epoch())
        for expected in ("PENDING", "PROCESSING"):
            if self._impl.replace(updated, {"status": expected}):
                return True
        return False

    def finish_import(self, import_id: str, status: str, *, reason=None, rows=()) -> bool:
        """Persist the outcome once; a terminal job is never overwritten."""
        import_id = require_import_id(import_id)
        pointer = self._impl.read(f"IMPORT#{import_id}", "OWNER")
        if not pointer:
            raise StoreError("NOT_FOUND", "Import not found.")
        item = self._impl.read(str(pointer.get("owner") or ""), f"IMP#{import_id}")
        if not item:
            raise StoreError("NOT_FOUND", "Import not found.")
        return self._finish(item, status, reason, rows)

    def get_import(self, session_id: str, import_id: str) -> dict:
        """Authorized status read; an overdue PENDING job reads as REFUSED/TIMEOUT."""
        session_pk = f"SESSION#{require_uuid(session_id, 'X-Solar-Session')}"
        import_id = require_import_id(import_id)
        item = self._impl.read(session_pk, f"IMP#{import_id}")
        if not item or int(item.get("expires_at") or 0) <= self._now_epoch():
            raise StoreError("NOT_FOUND", "Import not found.")
        status, reason, rows = (str(item.get("status") or "PENDING"),
                               item.get("reason"), item.get("rows") or [])
        if status in ("PENDING", "PROCESSING") and (
            self._now_epoch() >= int(item.get("processing_deadline") or 0)
        ):
            self._finish(item, "REFUSED", "TIMEOUT", [])
            status, reason, rows = "REFUSED", "TIMEOUT", []
        return {"v": 1, "import_id": import_id, "status": status,
                "reason": reason if status == "REFUSED" else None,
                "rows": rows if status == "REVIEW_REQUIRED" else []}

    # -- images ------------------------------------------------------------ #

    def stage_image(self, import_id: str, data: bytes, mime: str) -> str:
        import_id = require_import_id(import_id)
        key = f"imports/{import_id}/input.{IMAGE_SUFFIXES.get(mime, 'png')}"
        self._impl.put_image(key, data)
        return key

    def load_image(self, key: str) -> bytes:
        return self._impl.get_image(key)

    def delete_image(self, key: str) -> bool:
        """Immediate deletion; never raises, so a finally block stays clean."""
        try:
            return bool(self._impl.delete_image(key))
        except Exception:
            return False

    # -- AI budget --------------------------------------------------------- #

    def reserve_ai_quota(self, *, day=None, daily_limit=None, lifetime_limit=None) -> dict:
        """Reserve one unit in the daily and lifetime counters, or fail closed."""
        day = day or self._now().astimezone(timezone.utc).date().isoformat()
        daily_limit = int(daily_limit if daily_limit is not None
                          else os.environ.get("AI_DAILY_LIMIT", 66))
        lifetime_limit = int(lifetime_limit if lifetime_limit is not None
                             else os.environ.get("AI_LIFETIME_LIMIT", 200))
        if daily_limit < 1 or lifetime_limit < 1:
            raise StoreError("LIMIT", "AI budget is disabled.")
        daily = self._impl.increment(f"QUOTA#{day}", "SCOPE#AI", daily_limit, QUOTA_TTL_S)
        if daily is None:
            raise StoreError("LIMIT", "Daily AI budget is exhausted.")
        lifetime = self._impl.increment("QUOTA#LIFETIME", "SCOPE#AI", lifetime_limit,
                                        QUOTA_TTL_S)
        if lifetime is None:
            # Give the daily unit back: the lifetime cap is the binding one.
            self._refund(f"QUOTA#{day}", "SCOPE#AI")
            raise StoreError("LIMIT", "Lifetime AI budget is exhausted.")
        return {"day": day, "daily_used": daily, "lifetime_used": lifetime}

    def _refund(self, pk: str, sk: str) -> None:
        item = self._impl.read(pk, sk)
        if not item:
            return
        used = int(item.get("used") or 0)
        if used > 0:
            self._impl.replace(dict(item, used=used - 1), {"used": used})


def get_store(**kwargs) -> Store:
    """Factory used by api.py and import_worker.py."""
    return Store(**kwargs)


# --------------------------------------------------------------------------- #
# Offline self-check: the file backend, a temp directory, no AWS and no network
# --------------------------------------------------------------------------- #


def _selfcheck() -> int:
    import tempfile

    checks = 0

    def ok(label, condition):
        nonlocal checks
        if not condition:
            raise AssertionError(label)
        checks += 1
        print(f"PASS {label}")

    session = str(uuid.uuid4())
    other = str(uuid.uuid4())
    key = str(uuid.uuid4())
    import_id = "imp_" + key
    with tempfile.TemporaryDirectory() as directory:
        store = Store("file", local_dir=directory)
        record = {"run_id": "run_01", "model_rev": "m:v1", "weather": "replay",
                  "telemetry": "simulated", "action_code": "PRECHARGE_ADVISED",
                  "summary": {"window_date": "2024-01-14", "residual_kwh": 1.2,
                              "target_pct": 82, "net_wash_inr": -145.2}}
        first = store.append_evidence(session, key, record)
        again = store.append_evidence(session, key, dict(record, run_id="run_02"))
        ok("evidence appends once", first["created"] and not again["created"])
        ok("duplicate keeps the first receipt", again["run_id"] == "run_01")
        ok("another session sees none", store.list_evidence(other) == [])
        ok("evidence listed", [item["record_id"] for item in store.list_evidence(session)]
           == [first["record_id"]])

        created = store.create_import(session, import_id, object_key="", mime="image/png",
                                      byte_size=10)
        again_import = store.create_import(session, import_id, object_key="",
                                           mime="image/png", byte_size=10)
        ok("import created once", created["created"] and not again_import["created"])
        ok("pending status", again_import["status"] == "PENDING")
        staged = store.stage_image(import_id, b"\x89PNG\r\n\x1a\n", "image/png")
        claim = store.claim_import(import_id, staged)
        ok("pending job claimed", claim.claimed and claim.status == "PROCESSING")
        ok("second claim refused", not store.claim_import(import_id, staged).claimed)
        ok("finished with rows", store.finish_import(
            import_id, "REVIEW_REQUIRED",
            rows=[{"date": "2024-01-11", "energy_kwh": 10.5}]) is True)
        ok("terminal not overwritten", store.finish_import(
            import_id, "REFUSED", reason="TIMEOUT") is False)
        wire = store.get_import(session, import_id)
        ok("ready rows read back", wire["status"] == "REVIEW_REQUIRED"
           and wire["rows"] == [{"date": "2024-01-11", "energy_kwh": 10.5}])
        ok("image deleted", store.delete_image(staged))

        late_id = "imp_" + str(uuid.uuid4())
        store.create_import(session, late_id, object_key="", mime="image/jpeg",
                            byte_size=10)
        overdue = Store("file", local_dir=directory,
                        clock=lambda: _utc_now() + timedelta(seconds=IMPORT_DEADLINE_S + 5))
        late = overdue.claim_import(late_id, "")
        ok("overdue job refused", (not late.claimed) and late.reason == "TIMEOUT")
        ok("expired import hidden", _raises(lambda: Store(
            "file", local_dir=directory,
            clock=lambda: _utc_now() + timedelta(seconds=IMPORT_TTL_S + 5)
        ).get_import(session, import_id)))

        budget = Store("file", local_dir=directory)
        ok("quota reserves", budget.reserve_ai_quota(day="2026-12-18", daily_limit=2,
                                                    lifetime_limit=2)["daily_used"] == 1)
        ok("quota second", budget.reserve_ai_quota(day="2026-12-18", daily_limit=2,
                                                   lifetime_limit=2)["lifetime_used"] == 2)
        ok("quota fails closed", _raises(lambda: budget.reserve_ai_quota(
            day="2026-12-18", daily_limit=2, lifetime_limit=2)))
        ok("bad backend refused", _raises(lambda: Store("memory")))
        ok("bad session refused", _raises(lambda: budget.list_evidence("not-a-uuid")))
        ok("oversized rows refused", _raises(lambda: sanitize_rows(
            [{"date": "2024-01-01", "energy_kwh": 1.0}] * 15)))
        ok("dynamo conversion", to_dynamo({"a": 1.5, "b": None, "c": [2]})
           == {"a": Decimal("1.5"), "b": None, "c": [Decimal(2)]})
    print(f"{checks} store checks passed")
    return 0


def _raises(call) -> bool:
    try:
        call()
    except StoreError:
        return True
    return False


if __name__ == "__main__":
    raise SystemExit(_selfcheck())
