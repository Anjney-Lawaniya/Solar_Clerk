#!/usr/bin/env python3
# Solar_Clerk/scripts/bootstrap_aws.py
# py -3.12 scripts/bootstrap_aws.py --localstack --verify
# py -3.12 scripts/bootstrap_aws.py --profile solar-clerk --region ap-south-1 --worker-arn arn:...
# py -3.12 scripts/bootstrap_aws.py --dry-run
"""Create or verify the three resources deploy.py does not make (ROADMAP.md section 4).

Private S3 bucket (SSE-S3, one-day ``imports/`` lifecycle), the single
``solar-clerk-demo`` table (``pk``/``sk`` strings, on-demand, TTL on ``expires_at``)
and the Standard ``solar-clerk-import-demo`` machine built from
``infra/import-state-machine.asl.json``. Describe first and write only what is
missing, so a rerun changes nothing.

``--localstack`` targets ``AWS_ENDPOINT_URL`` with dummy credentials; a live run
takes ``--profile`` and ``--region``. IAM, the two Lambdas, API Gateway and Amplify
stay console steps.
"""

from __future__ import annotations

import argparse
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
LOCALSTACK_WORKER = "arn:aws:lambda:ap-south-1:000000000000:function:solar-clerk-import"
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
                        ("OLLAMA_MODEL", "llama3.2")],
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
    parser.add_argument("--region", default="ap-south-1")
    parser.add_argument("--suffix", default=None, help="bucket suffix to pin")
    parser.add_argument("--worker-arn", default=None, help="solar-clerk-import function ARN")
    parser.add_argument("--role-arn", default=None, help="Step Functions execution role")
    parser.add_argument("--ai", choices=("off", "strands", "nova"), default=None)
    parser.add_argument("--verify", action="store_true", help="real round trips, then describe")
    parser.add_argument("--dry-run", action="store_true", help="parse and print, no AWS calls")
    args = parser.parse_args(argv)
    args.ai = args.ai or ("strands" if args.localstack else "off")
    endpoint = os.environ.get("AWS_ENDPOINT_URL") or (
        LOCALSTACK_URL if args.localstack else None)
    worker = args.worker_arn or (LOCALSTACK_WORKER if args.localstack else "")
    definition(worker)                     # parse the ASL before any AWS call
    if args.dry_run:
        print("dry run: " + ASL_PATH.name + " parses, worker " + worker)
        print("dry run: would create " + BUCKET_PREFIX + (args.suffix or "<random>") + ", "
              + TABLE_NAME + ", " + STATE_MACHINE)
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
        arn = ensure_state_machine(sfn, worker, role)
        if args.verify:
            verify(s3, table, sfn, bucket, arn)
    except EndpointConnectionError:
        raise SystemExit("no AWS endpoint at " + str(endpoint or args.region)
                         + ": start LocalStack or set AWS_ENDPOINT_URL") from None
    print("\nPASS three resources ready in " + args.region
          + (" via " + str(endpoint) if endpoint else ""))
    print(env_block(bucket, arn, args, endpoint))
    return 0


if __name__ == "__main__":
    sys.exit(main())
