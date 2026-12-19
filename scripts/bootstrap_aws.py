#!/usr/bin/env python3
# Solar_Clerk/scripts/bootstrap_aws.py
# py -3.12 scripts/bootstrap_aws.py --localstack --verify
# py -3.12 scripts/bootstrap_aws.py --localstack --deploy-worker --verify
# py -3.12 scripts/bootstrap_aws.py --profile solar-clerk --region ap-southeast-2 --worker-arn arn:...
# py -3.12 scripts/bootstrap_aws.py --dry-run
"""Create or verify the three resources deploy.py does not make (ROADMAP.md section 4).

Private S3 bucket (SSE-S3, one-day ``imports/`` lifecycle), the single
``solar-clerk-demo`` table (``pk``/``sk`` strings, on-demand, TTL on ``expires_at``)
and the Standard ``solar-clerk-import-demo`` machine built from
``infra/import-state-machine.asl.json``. Describe first and write only what is
missing, so a rerun changes nothing.

``--localstack`` targets ``AWS_ENDPOINT_URL`` with dummy credentials; a live run
takes ``--profile`` and ``--region``. ``--deploy-worker`` is the LocalStack path that
puts a real function behind the workflow: it builds the under-100 KB archive through
``scripts/deploy.py``, creates or updates ``solar-clerk-import`` from it, and wires
that function's ARN into the ASL before the machine is created. With ``--verify`` it
then runs one real execution from a staged image to the refusal the workflow is
supposed to produce. IAM, the API Lambda, API Gateway and Amplify stay console steps.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASL_PATH = ROOT / "infra" / "import-state-machine.asl.json"
PLACEHOLDER = "{{IMPORT_LAMBDA_ARN}}"
BUCKET_PREFIX, TABLE_NAME = "solar-clerk-demo-", "solar-clerk-demo"
STATE_MACHINE, IMPORT_PREFIX = "solar-clerk-import-demo", "imports/"
LOCALSTACK_URL, LOCALSTACK_ACCOUNT = "http://localhost:4566", "000000000000"
DEFAULT_REGION = "ap-southeast-2"   # the region local and live agree on
# Inside a Lambda container the host LocalStack is not on localhost, so the function
# gets the documented container-side name rather than the script's endpoint.
LOCALSTACK_CONTAINER_URL = "http://localhost.localstack.cloud:4566"
WORKER_FUNCTION = "solar-clerk-import"
LOCALSTACK_WORKER = ("arn:aws:lambda:" + DEFAULT_REGION + ":" + LOCALSTACK_ACCOUNT
                     + ":function:" + WORKER_FUNCTION)
WORKER_HANDLER = "backend.import_worker.handler"
WORKER_RUNTIME = "python3.12"
WORKER_TIMEOUT_S, WORKER_MEMORY_MB = 30, 256
GATE_REFUSED, REFUSED_ERROR = "GateRefused", "ImportNotReady"
VERIFY_POLL_S, VERIFY_TIMEOUT_S, VERIFY_SETTLE_S = 1, 60, 0.5
VERIFY_PNG = base64.b64decode(   # a real 1x1 PNG: the gate sniffs the bytes it gets
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/"
    "q842iQAAAABJRU5ErkJggg==")
PUBLIC_BLOCK = {"BlockPublicAcls": True, "IgnorePublicAcls": True,
                "BlockPublicPolicy": True, "RestrictPublicBuckets": True}
ENCRYPTION = {"Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]}
LIFECYCLE = {"Rules": [{"ID": "expire-imports-1d", "Status": "Enabled",
                        "Filter": {"Prefix": IMPORT_PREFIX}, "Expiration": {"Days": 1}}]}


def definition(worker_arn: str) -> str:
    """Substitute the one placeholder, and refuse a file that is not section 4's ASL."""
    if ":function:" not in worker_arn:
        raise SystemExit("--worker-arn is not a Lambda function ARN: " + worker_arn)
    text = ASL_PATH.read_text(encoding="utf-8")
    if PLACEHOLDER not in text:
        raise SystemExit(ASL_PATH.name + " no longer contains " + PLACEHOLDER)
    document = json.loads(text.replace(PLACEHOLDER, worker_arn))
    if document.get("StartAt") != "ExtractAndGate" or len(document["States"]) != 3:
        raise SystemExit(ASL_PATH.name + " is not the three-state section 4 workflow")
    return json.dumps(document, indent=2)


def missing(error, *codes) -> bool:
    """A head/describe call reports not-found with a typed code, not a bare exception."""
    from botocore.exceptions import ClientError

    return isinstance(error, ClientError) and error.response["Error"]["Code"] in codes


def ensure_bucket(s3, requested):
    """Reuse the existing solar-clerk-demo-* bucket, so a rerun never forks storage."""
    name = BUCKET_PREFIX + requested if requested else ""
    if not name:
        found = [bucket["Name"] for bucket in s3.list_buckets().get("Buckets", [])
                 if bucket["Name"].startswith(BUCKET_PREFIX)]
        name = found[0] if found else BUCKET_PREFIX + secrets.token_hex(3)
    try:
        s3.head_bucket(Bucket=name)
    except Exception as error:
        if not missing(error, "404", "NoSuchBucket", "NotFound"):
            raise
        region = s3.meta.region_name
        s3.create_bucket(Bucket=name, **({} if region == "us-east-1" else {
            "CreateBucketConfiguration": {"LocationConstraint": region}}))
    s3.put_public_access_block(Bucket=name, PublicAccessBlockConfiguration=PUBLIC_BLOCK)
    s3.put_bucket_encryption(Bucket=name, ServerSideEncryptionConfiguration=ENCRYPTION)
    s3.put_bucket_lifecycle_configuration(Bucket=name, LifecycleConfiguration=LIFECYCLE)
    print("PASS s3 " + name + ": private, SSE-S3, " + IMPORT_PREFIX + " expires in 1 day")
    return name


def ensure_table(ddb):
    try:
        ddb.describe_table(TableName=TABLE_NAME)
    except Exception as error:
        if not missing(error, "ResourceNotFoundException"):
            raise
        ddb.create_table(TableName=TABLE_NAME, BillingMode="PAY_PER_REQUEST",
                         AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                                               {"AttributeName": "sk", "AttributeType": "S"}],
                         KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"},
                                    {"AttributeName": "sk", "KeyType": "RANGE"}])
        ddb.get_waiter("table_exists").wait(TableName=TABLE_NAME)
    ttl = ddb.describe_time_to_live(TableName=TABLE_NAME)["TimeToLiveDescription"]
    if ttl.get("TimeToLiveStatus") not in ("ENABLED", "ENABLING"):
        ddb.update_time_to_live(TableName=TABLE_NAME, TimeToLiveSpecification={
            "Enabled": True, "AttributeName": "expires_at"})
    print("PASS dynamodb " + TABLE_NAME + ": pk/sk strings, on-demand, TTL on expires_at")


def ensure_state_machine(sfn, worker_arn, role_arn):
    text = definition(worker_arn)
    found = next((machine for machine in sfn.list_state_machines().get("stateMachines", [])
                  if machine["name"] == STATE_MACHINE), None)
    if found is None:
        arn = sfn.create_state_machine(name=STATE_MACHINE, definition=text,
                                       roleArn=role_arn, type="STANDARD")["stateMachineArn"]
        print("PASS step functions " + STATE_MACHINE + ": created, Standard")
        return arn
    arn = found["stateMachineArn"]
    detail = sfn.describe_state_machine(stateMachineArn=arn)
    if json.loads(detail["definition"]) != json.loads(text):
        sfn.update_state_machine(stateMachineArn=arn, definition=text,
                                 roleArn=detail.get("roleArn") or role_arn)
        print("PASS step functions " + STATE_MACHINE + ": definition updated")
    else:
        print("PASS step functions " + STATE_MACHINE + ": already matches the ASL")
    return arn


def verify(s3, table, sfn, bucket, arn):
    """A real round trip in each service; a describe alone would prove nothing."""
    key = IMPORT_PREFIX + "verify-" + uuid.uuid4().hex + ".json"
    body = json.dumps({"verify": True}).encode("utf-8")
    s3.put_object(Bucket=bucket, Key=key, Body=body)
    read = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    s3.delete_object(Bucket=bucket, Key=key)
    if read != body:
        raise SystemExit("verify: s3 gave back " + str(len(read)) + " bytes, not " + str(len(body)))
    print("PASS verify s3 put/get/delete: " + str(len(read)) + " bytes round-tripped")
    item = {"pk": "VERIFY#" + uuid.uuid4().hex, "sk": "VERIFY",
            "expires_at": int(time.time()) + 300}
    key = {"pk": item["pk"], "sk": item["sk"]}
    table.put_item(Item=item)                     # the resource marshals the types
    stored = table.get_item(Key=key, ConsistentRead=True).get("Item")
    table.delete_item(Key=key)
    if not stored or stored["pk"] != item["pk"]:
        raise SystemExit("verify: dynamodb did not return the item it stored")
    print("PASS verify dynamodb put/get/delete")
    detail = sfn.describe_state_machine(stateMachineArn=arn)
    if detail["type"] != "STANDARD":
        raise SystemExit("verify: the state machine is not STANDARD")
    print("PASS verify step functions describe: " + detail["status"] + ", "
          + str(len(json.loads(detail["definition"])["States"])) + " states")


def load_deploy():
    """Import scripts/deploy.py as a module; scripts/ is a folder, not a package."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "solar_clerk_deploy", ROOT / "scripts" / "deploy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def worker_archive(path=None, stage="demo") -> Path:
    """Build the archive through deploy.py, or verify the one passed with --worker-zip.

    Either way the 100 KB build gate and the allowlist are the deploy script's, not a
    second copy of them, so the function can never carry an unvetted archive.
    """
    deploy = load_deploy()
    if path:
        target = Path(path)
        if not target.is_file():
            raise SystemExit("no such archive: " + str(target))
    else:
        target = deploy.build(deploy.DIST / ("solar-clerk-" + stage + "-build.zip"))
    if deploy.report(target, deploy.verify(target)):
        raise SystemExit("the worker archive fails the 100 KB build gate")
    return target


def worker_environment(bucket, args) -> dict:
    """LocalStack storage, the template gate and no model inside the stdlib container."""
    return {"Variables": {
        "STORE_BACKEND": "dynamo",
        "TABLE_NAME": TABLE_NAME,
        "DATA_BUCKET": bucket,
        "AWS_REGION": args.region,
        "STORE_REGION": args.region,
        "AWS_ENDPOINT_URL": LOCALSTACK_CONTAINER_URL,
        "AI_ENABLED": "false",
    }}


def worker_store(bucket, region):
    """The same dynamo Store the function uses, so the verify stages through it."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from backend.store import Store

    return Store("dynamo", table_name=TABLE_NAME, bucket=bucket, region=region)


def ensure_worker(lam, role, archive, bucket, args) -> str:
    """Create or update the import function from the built archive; return its ARN."""
    code = {"ZipFile": Path(archive).read_bytes()}
    config = {"Runtime": WORKER_RUNTIME, "Handler": WORKER_HANDLER, "Role": role,
              "Timeout": WORKER_TIMEOUT_S, "MemorySize": WORKER_MEMORY_MB,
              "Environment": worker_environment(bucket, args)}
    try:
        lam.get_function(FunctionName=WORKER_FUNCTION)
    except Exception as error:
        if not missing(error, "ResourceNotFoundException", "404"):
            raise
        lam.create_function(FunctionName=WORKER_FUNCTION, Code=code,
                            PackageType="Zip", **config)
        lam.get_waiter("function_active_v2").wait(FunctionName=WORKER_FUNCTION)
        action = "created"
    else:
        lam.update_function_code(FunctionName=WORKER_FUNCTION, **code)
        lam.get_waiter("function_updated_v2").wait(FunctionName=WORKER_FUNCTION)
        lam.update_function_configuration(FunctionName=WORKER_FUNCTION, **config)
        lam.get_waiter("function_updated_v2").wait(FunctionName=WORKER_FUNCTION)
        action = "updated"
    arn = lam.get_function(FunctionName=WORKER_FUNCTION)["Configuration"]["FunctionArn"]
    print("PASS lambda " + WORKER_FUNCTION + ": " + action + ", " + WORKER_RUNTIME
          + ", " + WORKER_HANDLER + ", " + str(len(code["ZipFile"])) + " bytes, AI off")
    return arn


def execution_history(sfn, execution_arn) -> list:
    """Every page of the history, so a long run is never judged on its first page."""
    events, token = [], None
    while True:
        page = sfn.get_execution_history(
            executionArn=execution_arn, maxResults=1000,
            **({"nextToken": token} if token else {}))
        events.extend(page.get("events", []))
        token = page.get("nextToken")
        if not token:
            return events


def execution_facts(events) -> dict:
    """Which states ran and which error ended the run, read from the history shape.

    A ``GetExecutionHistory`` event has no ``type`` member: the kind of event is the
    name of its one ``*EventDetails`` member, so ``stateEnteredEventDetails`` is a
    StateEntered and ``lambdaFunctionFailedEventDetails`` is a LambdaFunctionFailed.
    Matching on ``event["type"]`` therefore matched nothing and left every state list
    empty even on a correct run, so the kind comes from the detail member's name.
    """
    facts = {"entered": [], "exited": [], "error": None}
    for event in events:
        key = next((name for name in event if name.endswith("EventDetails")), "")
        details = event.get(key) if key else {}
        if not isinstance(details, dict):
            details = {}
        kind = (key[:-len("EventDetails")] if key else str(event.get("type") or "")).lower()
        if kind.endswith("stateentered"):
            facts["entered"].append(details.get("name"))
        elif kind.endswith("stateexited"):
            facts["exited"].append(details.get("name"))
        elif kind.endswith("taskfailed") or kind.endswith("lambdafunctionfailed"):
            facts["error"] = details.get("error") or facts["error"]
    return facts


def await_execution(sfn, execution_arn) -> tuple:
    """Poll to a terminal status, then read which states ran and which error ended it."""
    deadline = time.time() + VERIFY_TIMEOUT_S
    while True:
        detail = sfn.describe_execution(executionArn=execution_arn)
        if detail.get("status") != "RUNNING":
            break
        if time.time() >= deadline:
            raise SystemExit("verify: the execution is still RUNNING after "
                             + str(VERIFY_TIMEOUT_S) + "s, so the worker never returned; "
                             "a correct refusal finishes in about 3s: " + execution_arn)
        time.sleep(VERIFY_POLL_S)
    facts = execution_facts(execution_history(sfn, execution_arn))
    if not facts["entered"]:      # a terminal status can land just before its last event
        time.sleep(VERIFY_SETTLE_S)
        facts = execution_facts(execution_history(sfn, execution_arn))
    return detail, facts


def verify_worker(s3, sfn, store, bucket, arn) -> None:
    """One real execution from a staged image through the workflow to its refusal.

    The import function runs with ``AI_ENABLED=false``, so the deterministic gate must
    refuse the job and raise ``GateRefused``. ``Refused`` is a ``Fail`` state, so a
    correct run ends FAILED with ``ImportNotReady`` and the history shows
    ``ExtractAndGate`` handing over to ``Refused``; a SUCCEEDED execution would mean
    the gate let something through, which is the one thing it must never do here.
    """
    session = str(uuid.uuid4())
    import_id = "imp_" + uuid.uuid4().hex[:12]
    store.create_import(session, import_id, object_key="", mime="image/png",
                        byte_size=len(VERIFY_PNG))
    key = store.stage_image(import_id, VERIFY_PNG, "image/png")
    if store.load_image(key) != VERIFY_PNG:
        raise SystemExit("verify: the staged image did not read back from " + bucket)
    print("PASS verify staged " + key + ": " + str(len(VERIFY_PNG))
          + " bytes in S3, PENDING row in DynamoDB")
    started = sfn.start_execution(
        stateMachineArn=arn, name=import_id,
        input=json.dumps({"import_id": import_id, "object_key": key,
                          "dc_kwp": 3, "ac_kw": 3}, separators=(",", ":")))
    execution_arn = started["executionArn"]
    detail, facts = await_execution(sfn, execution_arn)
    status, error = detail.get("status"), detail.get("error")
    if status == "SUCCEEDED":
        raise SystemExit("verify: the execution SUCCEEDED, so the gate let the import "
                         "through instead of refusing it: " + execution_arn)
    if facts["error"] != GATE_REFUSED:
        raise SystemExit("verify: ExtractAndGate ended with " + str(facts["error"])
                         + ", not " + GATE_REFUSED + " (entered " + str(facts["entered"])
                         + "): " + execution_arn)
    if "ExtractAndGate" not in facts["exited"] or "Refused" not in facts["entered"]:
        raise SystemExit("verify: the " + GATE_REFUSED + " catch did not reach Refused: "
                         "entered " + str(facts["entered"]) + ", exited "
                         + str(facts["exited"]) + ": " + execution_arn)
    if status != "FAILED" or error != REFUSED_ERROR:
        raise SystemExit("verify: expected FAILED/" + REFUSED_ERROR + ", got "
                         + str(status) + "/" + str(error) + ": " + execution_arn)
    row = store.get_import(session, import_id)
    if row.get("status") != "REFUSED" or row.get("reason") != "AI_UNAVAILABLE":
        raise SystemExit("verify: the worker stored " + str(row.get("status")) + "/"
                         + str(row.get("reason")) + ", not REFUSED/AI_UNAVAILABLE")
    print("PASS verify worker stored REFUSED/AI_UNAVAILABLE for " + import_id)
    if not object_gone(s3, bucket, key):
        raise SystemExit("verify: the staged image is still in S3: " + key)
    print("PASS verify worker deleted " + key + " in its finally block")
    print("PASS verify execution reached Refused via " + GATE_REFUSED + " (" + str(status)
          + "/" + str(error) + ", " + execution_arn + ")")


def object_gone(s3, bucket, key) -> bool:
    """A deleted staged image answers a head call with a typed not-found."""
    try:
        s3.head_object(Bucket=bucket, Key=key)
    except Exception as error:
        return missing(error, "404", "NoSuchKey", "NotFound")
    return False


def env_block(bucket, arn, args, endpoint):
    """Copy-pasteable PowerShell for `python -m backend.api --serve` on what we built."""
    env = [("AWS_REGION", args.region), ("STORE_BACKEND", "dynamo"),
           ("TABLE_NAME", TABLE_NAME), ("DATA_BUCKET", bucket),
           ("IMPORT_STATE_MACHINE_ARN", arn), ("WORKFLOW_ENABLED", "true"),
           ("EVIDENCE_ENABLED", "true")]
    if endpoint:
        env += [("AWS_ENDPOINT_URL", endpoint), ("AWS_ACCESS_KEY_ID", "test"),
                ("AWS_SECRET_ACCESS_KEY", "test")]
    env += {"strands": [("AI_ENABLED", "true"), ("AI_BACKEND", "strands"),
                        ("OLLAMA_HOST", "http://127.0.0.1:11434"),
                        ("OLLAMA_MODEL", "qwen3-vl:4b-instruct")],
            "nova": [("AI_ENABLED", "true"), ("AI_BACKEND", "nova"),
                     ("BEDROCK_REGION", args.region),
                     ("BEDROCK_MODEL_ID", "apac.amazon.nova-lite-v1:0")],
            }.get(args.ai, [("AI_ENABLED", "false")])
    lines = "\n".join('$env:' + key + ' = "' + str(value) + '"' for key, value in env)
    return lines + "\n\npython -m backend.api --serve --port 8000"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Create or verify the Solar Clerk AWS resources.")
    parser.add_argument("--localstack", action="store_true",
                        help="LocalStack on AWS_ENDPOINT_URL with dummy credentials")
    parser.add_argument("--profile", default=None, help="named AWS CLI profile, live only")
    parser.add_argument("--region", default=DEFAULT_REGION)
    parser.add_argument("--suffix", default=None, help="bucket suffix to pin")
    parser.add_argument("--worker-arn", default=None, help="solar-clerk-import function ARN")
    parser.add_argument("--role-arn", default=None, help="Step Functions execution role")
    parser.add_argument("--ai", choices=("off", "strands", "nova"), default=None)
    parser.add_argument("--deploy-worker", action="store_true",
                        help="LocalStack: build the ZIP, create or update the import "
                             "Lambda and wire its ARN into the state machine")
    parser.add_argument("--worker-zip", default=None,
                        help="use this archive instead of building one with deploy.py")
    parser.add_argument("--stage", default="demo", help="archive stage name to build")
    parser.add_argument("--verify", action="store_true", help="real round trips, then describe")
    parser.add_argument("--dry-run", action="store_true", help="parse and print, no AWS calls")
    args = parser.parse_args(argv)
    args.ai = args.ai or ("strands" if args.localstack else "off")
    if args.deploy_worker and not args.localstack:
        raise SystemExit("--deploy-worker is the LocalStack path: add --localstack")
    endpoint = os.environ.get("AWS_ENDPOINT_URL") or (
        LOCALSTACK_URL if args.localstack else None)
    worker = args.worker_arn or (LOCALSTACK_WORKER if args.localstack else "")
    if args.dry_run and not worker:        # a dry run needs the ASL, not a real ARN
        worker = "arn:aws:lambda:" + args.region + ":<account>:function:" + WORKER_FUNCTION
    definition(worker)                     # parse the ASL before any AWS call
    if args.dry_run:
        print("dry run: " + ASL_PATH.name + " parses, worker " + worker)
        print("dry run: would create " + BUCKET_PREFIX + (args.suffix or "<random>") + ", "
              + TABLE_NAME + ", " + STATE_MACHINE)
        if args.deploy_worker:
            print("dry run: would build the archive through scripts/deploy.py, create or "
                  "update " + WORKER_FUNCTION + " (" + WORKER_RUNTIME + ", "
                  + WORKER_HANDLER + ") and wire its ARN into " + STATE_MACHINE)
            print("dry run: worker env " + json.dumps(
                worker_environment("<bucket>", args)["Variables"], sort_keys=True))
        print(env_block(BUCKET_PREFIX + (args.suffix or "<suffix>"),
                        "arn:aws:states:" + args.region + ":<account>:stateMachine:"
                        + STATE_MACHINE, args, endpoint))
        return 0
    try:
        import boto3   # only a real run needs the SDK
        from botocore.exceptions import EndpointConnectionError
    except ImportError:
        raise SystemExit("boto3 is required for a real run (--dry-run is offline)") from None
    if args.localstack:
        os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
        os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
    session = boto3.session.Session(
        profile_name=None if args.localstack else args.profile, region_name=args.region)
    s3 = session.client("s3", endpoint_url=endpoint)
    ddb = session.client("dynamodb", endpoint_url=endpoint)
    sfn = session.client("stepfunctions", endpoint_url=endpoint)
    table = session.resource("dynamodb", endpoint_url=endpoint).Table(TABLE_NAME)
    account = (LOCALSTACK_ACCOUNT if args.localstack
               else session.client("sts").get_caller_identity()["Account"])
    role = args.role_arn or "arn:aws:iam::" + account + ":role/solar-clerk-sfn-demo"
    try:
        bucket = ensure_bucket(s3, args.suffix)
        ensure_table(ddb)
        if args.deploy_worker:
            archive = worker_archive(args.worker_zip, args.stage)
            worker = ensure_worker(session.client("lambda", endpoint_url=endpoint),
                                   role, archive, bucket, args)
        arn = ensure_state_machine(sfn, worker, role)
        if args.deploy_worker:
            print("PASS worker arn " + worker + " wired into " + STATE_MACHINE
                  + " (" + arn + ")")
            print("note: `aws logs tail` shows " + WORKER_FUNCTION + " output only when "
                  "LocalStack runs the logs service; the documented docker run starts all "
                  "services, so keep logs in SERVICES if you trim the list")
        if args.verify:
            verify(s3, table, sfn, bucket, arn)
            if args.deploy_worker:
                # store.py builds its own clients, so the script's endpoint travels
                # in the environment variable boto3 reads for every service.
                os.environ["AWS_ENDPOINT_URL"] = str(endpoint)
                verify_worker(s3, sfn, worker_store(bucket, args.region), bucket, arn)
    except EndpointConnectionError:
        raise SystemExit("no AWS endpoint at " + str(endpoint or args.region)
                         + ": start LocalStack or set AWS_ENDPOINT_URL") from None
    print("\nPASS three resources ready in " + args.region
          + (" via " + str(endpoint) if endpoint else ""))
    print(env_block(bucket, arn, args, endpoint))
    return 0


if __name__ == "__main__":
    sys.exit(main())
