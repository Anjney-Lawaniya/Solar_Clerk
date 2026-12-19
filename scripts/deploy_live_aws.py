#!/usr/bin/env python3
# Solar_Clerk/scripts/deploy_live_aws.py
# py -3.12 scripts/deploy_live_aws.py --profile solar-clerk --dry-run
# py -3.12 scripts/deploy_live_aws.py --profile solar-clerk --verify
# py -3.12 scripts/deploy_live_aws.py --profile solar-clerk --region ap-southeast-2 \
#     --stage live --worker-zip dist/solar-clerk-live-<digest>.zip
"""Create or update the live Solar Clerk stack in one region, with AI off.

Spec: ROADMAP.md section 4 ("Repeatable code deploy", "IAM", "HTTP API") and section
8 ("end to end"). This is the live sibling of ``scripts/bootstrap_aws.py``: the same
resources and the same ASL, but the names, the least-privilege roles, the API function
and the HTTP API a real deployment needs. Describe first and write only what differs,
so a rerun changes nothing.

What it creates or updates, in order:

    iam        three roles: worker (table, bucket, its own log stream), api (the same
               plus states:StartExecution) and step functions (invoke the worker only)
    s3         private ``solar-clerk-<stage>-<acct_hash>``: block public access,
               SSE-S3, ``imports/`` expires in one day
    dynamodb   ``solar-clerk-<stage>``: string ``pk``/``sk``, on-demand, TTL on
               ``expires_at``
    lambda     ``solar-clerk-import`` and ``solar-clerk-api`` on python3.12, 30 s and
               256 MB, from the archive ``scripts/deploy.py`` built and gated
    states     Standard ``solar-clerk-import-<stage>`` from
               ``infra/import-state-machine.asl.json`` wired to the real worker ARN
    apigateway ``solar-clerk-api-<stage>``: ``$default`` route and auto-deploy stage,
               Lambda proxy at payload format 2.0, invoke permission, CORS for the
               Pages origin and the two local dev origins

``--verify`` then proves the deployment from outside: the live ``/v1/health``, a live
``/v1/runs`` with the fault-sim preset, a preflight, and one real Step Functions
execution from a staged image through ``ExtractAndGate`` to ``Refused``, including the
DynamoDB row and the deleted S3 object. It finishes with ``LIVE_API_URL=``.

Two rules this script exists to keep:

    AI off     both functions get ``AI_ENABLED=false``. The extraction gate is the
               only extractor, so an import ends REFUSED/AI_UNAVAILABLE, never a
               model's guess.
    no LocalStack  a live deploy refuses to start while ``AWS_ENDPOINT_URL`` is set,
               so a laptop that still exports the LocalStack endpoint cannot point a
               live stack at localhost by accident.

``AWS_REGION`` is reserved by Lambda and is never put in a function's environment; the
runtime sets it. The functions read ``DYNAMO_TABLE`` and ``IMPORT_BUCKET``.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGION = "ap-southeast-2"
DEFAULT_STAGE = "live"
RUNTIME = "python3.12"
WORKER_HANDLER = "backend.import_worker.handler"
API_HANDLER = "backend.api.handler"
WORKER_FUNCTION, API_FUNCTION = "solar-clerk-import", "solar-clerk-api"
# The gateway must outlive the function. An HTTP API integration caps at 30 s, so the
# function gets 25 s and the integration the full 30 s: a run that reaches the ceiling
# still answers with the v1 error envelope and CORS, instead of being cut off by the
# gateway with a bare 504 that a browser cannot even read.
FUNCTION_TIMEOUT_S = 25
INTEGRATION_TIMEOUT_MS = 30_000

# Route-level throttling on the $default stage, so a public URL is not an open tap.
# The judge's page makes about three calls per run (health, one run, one receipt), all
# from one browser, so 8 requests a second sustained with a burst of 16 is far above a
# person clicking and far below a loop. The refusal is the gateway's own 429, which is
# the one limit the Lambda cannot serve itself.
THROTTLE_RATE_LIMIT = 8.0
THROTTLE_BURST_LIMIT = 16
TIMEOUT_S, MEMORY_MB = FUNCTION_TIMEOUT_S, 256
LOG_RETENTION_DAYS = 14
PAGE_ORIGIN = "https://anjney-lawaniya.github.io"
CORS_ORIGINS = (PAGE_ORIGIN, "http://localhost:5173", "http://127.0.0.1:5173")
CORS_HEADERS = ("content-type", "x-solar-session", "idempotency-key")
IAM_PROPAGATION_S, IAM_POLL_S = 20, 2
RESERVED_ENV = ("AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ACCESS_KEY_ID",
                "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")
PROPAGATION_CODES = ("InvalidParameterValueException", "AccessDeniedException",
                     "NoSuchEntity", "Throttling", "ValidationException")
GAP_FRACTION = 0.25          # a residual this large is the unexplained repeat
GAP_DAYS = 2                 # how many such days the fault-sim preset must show


# --------------------------------------------------------------------------- #
# Names and policies
# --------------------------------------------------------------------------- #


class Names:
    """Every resource name for one stage, with the account hash the bucket needs."""

    def __init__(self, stage: str, account: str):
        digest = hashlib.sha256(str(account).encode("utf-8")).hexdigest()[:8]
        self.stage = stage
        self.table = "solar-clerk-" + stage
        self.bucket = "solar-clerk-" + stage + "-" + digest
        self.worker = WORKER_FUNCTION
        self.api = API_FUNCTION
        self.machine = "solar-clerk-import-" + stage
        self.http_api = "solar-clerk-api-" + stage
        self.worker_role = "solar-clerk-" + stage + "-worker-role"
        self.api_role = "solar-clerk-" + stage + "-api-role"
        self.sfn_role = "solar-clerk-" + stage + "-sfn-role"


def trust_policy(service: str) -> dict:
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"Service": service},
         "Action": "sts:AssumeRole"}]}


def table_arn(region, account, table) -> str:
    return f"arn:aws:dynamodb:{region}:{account}:table/{table}"


def bucket_arn(bucket) -> str:
    return "arn:aws:s3:::" + bucket


def objects_arn(bucket) -> str:
    return bucket_arn(bucket) + "/imports/*"


def log_arn(region, account, function) -> str:
    return f"arn:aws:logs:{region}:{account}:log-group:/aws/lambda/{function}:*"


def machine_arn(region, account, machine) -> str:
    return f"arn:aws:states:{region}:{account}:stateMachine:{machine}"


def log_statements(region, account, function) -> list:
    return [{"Effect": "Allow",
             "Action": ["logs:CreateLogStream", "logs:PutLogEvents"],
             "Resource": [log_arn(region, account, function)]}]


def table_statements(region, account, table) -> list:
    return [{"Effect": "Allow",
             "Action": ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem",
                        "dynamodb:Query", "dynamodb:DeleteItem"],
             "Resource": [table_arn(region, account, table)]}]


def object_statements(bucket) -> list:
    return [{"Effect": "Allow",
             "Action": ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"],
             "Resource": [objects_arn(bucket)]}]


def worker_policy(region, account, names) -> dict:
    """The worker reads and writes its own job rows and staged images, nothing else."""
    return {"Version": "2012-10-17", "Statement":
            log_statements(region, account, names.worker)
            + table_statements(region, account, names.table)
            + object_statements(names.bucket)}


def api_policy(region, account, names) -> dict:
    """The API adds exactly one permission to the worker's: start an execution."""
    return {"Version": "2012-10-17", "Statement":
            log_statements(region, account, names.api)
            + table_statements(region, account, names.table)
            + object_statements(names.bucket)
            + [{"Effect": "Allow", "Action": ["states:StartExecution"],
                "Resource": [machine_arn(region, account, names.machine)]}]}


def sfn_policy(worker_arn) -> dict:
    """The state machine may invoke one function and nothing else."""
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": ["lambda:InvokeFunction"],
         "Resource": [worker_arn]}]}


def worker_environment(names) -> dict:
    """Dynamo plus the private bucket, and the gate only: no model in this container."""
    return {"STORE_BACKEND": "dynamo", "DYNAMO_TABLE": names.table,
            "IMPORT_BUCKET": names.bucket, "AI_ENABLED": "false"}


def build_id() -> str:
    """The commit this archive was built from, stamped into the function environment.

    Without it health.build answers the source constant ``git-commit`` and nothing on the
    wire says which commit is live, so "is the redeploy out" can only be answered by
    behaviour. The deploy script runs from a checkout, so the answer is one git call; a
    checkout git cannot read says ``unknown`` rather than guessing.
    """
    try:
        finished = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short=12", "HEAD"],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  timeout=15)
        commit = finished.stdout.decode("ascii", "replace").strip()
        return commit or "unknown"
    except Exception:
        return "unknown"


def api_environment(names, machine) -> dict:
    return {"STORE_BACKEND": "dynamo", "DYNAMO_TABLE": names.table,
            "IMPORT_BUCKET": names.bucket, "WORKFLOW_ENABLED": "true",
            "IMPORT_STATE_MACHINE_ARN": machine, "AI_ENABLED": "false",
            "SOLAR_BUILD": build_id()}


def check_environment(variables: dict, label: str) -> dict:
    """Refuse a reserved key: Lambda rejects AWS_REGION in Variables, so never send it."""
    reserved = [name for name in variables if name in RESERVED_ENV]
    if reserved:
        raise SystemExit(label + " environment sets a reserved key: " + ", ".join(reserved)
                         + ". The runtime supplies the region.")
    return variables


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #


def load_sibling(name: str):
    """Import scripts/bootstrap_aws.py; scripts/ is a folder, not a package."""
    spec = importlib.util.spec_from_file_location(
        "solar_clerk_" + name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def refuse_localstack() -> None:
    """A live deploy must never inherit a LocalStack endpoint from the environment."""
    endpoint = os.environ.get("AWS_ENDPOINT_URL")
    if endpoint:
        raise SystemExit("AWS_ENDPOINT_URL is set (" + endpoint + "), so this looks like "
                         "a LocalStack session. Unset it before a live deploy: "
                         "scripts/bootstrap_aws.py --localstack is the local path.")


def client_error_code(error) -> str:
    return str(getattr(error, "response", {}).get("Error", {}).get("Code") or "")


def retry(call, label: str, timeout: float = IAM_PROPAGATION_S, base: float = 1.0):
    """Retry a call that can fail while a new IAM role propagates, with backoff."""
    deadline, delay = time.time() + timeout, base
    while True:
        try:
            return call()
        except Exception as error:      # narrowed by the code check on the next line
            if client_error_code(error) not in PROPAGATION_CODES or time.time() + delay > deadline:
                raise
            print("  " + label + " answered " + client_error_code(error)
                  + ", retrying in " + str(int(delay)) + "s (IAM propagation)")
            time.sleep(delay)
            delay = min(delay * 2, 8.0)


# --------------------------------------------------------------------------- #
# IAM
# --------------------------------------------------------------------------- #


def await_role(iam, name: str, timeout: float = IAM_PROPAGATION_S) -> None:
    """Read the role back until it exists; a fresh role is briefly invisible."""
    deadline = time.time() + timeout
    while True:
        try:
            iam.get_role(RoleName=name)
            return
        except Exception as error:
            if client_error_code(error) not in ("NoSuchEntity", "Throttling"):
                raise
            if time.time() >= deadline:
                raise SystemExit("iam " + name + " did not appear within "
                                 + str(int(timeout)) + "s")
            time.sleep(IAM_POLL_S)


def ensure_role(iam, name: str, service: str, policy: dict, description: str) -> str:
    """Create the role or update its trust policy, then attach the inline policy."""
    document = json.dumps(trust_policy(service))
    try:
        iam.create_role(RoleName=name, AssumeRolePolicyDocument=document,
                        Description=description)
        action = "created"
    except Exception as error:
        if client_error_code(error) not in ("EntityAlreadyExists", "NoSuchEntity"):
            raise
        iam.update_assume_role_policy(RoleName=name, PolicyDocument=document)
        action = "updated"
    await_role(iam, name)
    retry(lambda: iam.put_role_policy(RoleName=name, PolicyName=name + "-inline",
                                      PolicyDocument=json.dumps(policy)),
          "iam " + name)
    arn = iam.get_role(RoleName=name)["Role"]["Arn"]
    print("PASS iam " + name + ": " + action + ", " + str(len(policy["Statement"]))
          + " inline statements, trusts " + service)
    return arn


def worker_function_arn(region, account, names) -> str:
    """The ARN Lambda assigns to the worker; a policy can name it before it exists."""
    return "arn:aws:lambda:" + region + ":" + account + ":function:" + names.worker


def ensure_roles(iam, names, region, account) -> dict:
    """The three roles, each with its least-privilege inline policy."""
    worker_arn = ensure_role(iam, names.worker_role, "lambda.amazonaws.com",
                             worker_policy(region, account, names),
                             "Solar Clerk import worker: table, bucket, logs")
    api_arn = ensure_role(iam, names.api_role, "lambda.amazonaws.com",
                          api_policy(region, account, names),
                          "Solar Clerk HTTP API: table, bucket, logs, start execution")
    sfn_arn = ensure_role(iam, names.sfn_role, "states.amazonaws.com",
                          sfn_policy(worker_function_arn(region, account, names)),
                          "Solar Clerk state machine: invoke the import worker only")
    return {"worker": worker_arn, "api": api_arn, "sfn": sfn_arn}


# --------------------------------------------------------------------------- #
# S3, DynamoDB, CloudWatch
# --------------------------------------------------------------------------- #


def ensure_bucket(s3, names, region, bootstrap) -> str:
    """Private bucket: block public access, SSE-S3, and a one-day expiry on imports/."""
    try:
        s3.head_bucket(Bucket=names.bucket)
        action = "reused"
    except Exception as error:
        if client_error_code(error) not in ("404", "NoSuchBucket", "NotFound"):
            raise
        s3.create_bucket(Bucket=names.bucket, **({} if region == "us-east-1" else {
            "CreateBucketConfiguration": {"LocationConstraint": region}}))
        action = "created"
    s3.put_public_access_block(Bucket=names.bucket,
                               PublicAccessBlockConfiguration=bootstrap.PUBLIC_BLOCK)
    s3.put_bucket_encryption(Bucket=names.bucket,
                             ServerSideEncryptionConfiguration=bootstrap.ENCRYPTION)
    s3.put_bucket_lifecycle_configuration(Bucket=names.bucket,
                                          LifecycleConfiguration=bootstrap.LIFECYCLE)
    print("PASS s3 " + names.bucket + ": " + action + ", public access blocked, SSE-S3, "
          + "imports/ expires in 1 day")
    return names.bucket


def ensure_table(ddb, names) -> str:
    """String pk/sk, on-demand billing, TTL on expires_at."""
    try:
        ddb.describe_table(TableName=names.table)
        action = "reused"
    except Exception as error:
        if client_error_code(error) != "ResourceNotFoundException":
            raise
        ddb.create_table(TableName=names.table, BillingMode="PAY_PER_REQUEST",
                         AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                                               {"AttributeName": "sk", "AttributeType": "S"}],
                         KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"},
                                    {"AttributeName": "sk", "KeyType": "RANGE"}])
        ddb.get_waiter("table_exists").wait(TableName=names.table)
        action = "created"
    ttl = ddb.describe_time_to_live(TableName=names.table)["TimeToLiveDescription"]
    if ttl.get("TimeToLiveStatus") not in ("ENABLED", "ENABLING"):
        ddb.update_time_to_live(TableName=names.table, TimeToLiveSpecification={
            "Enabled": True, "AttributeName": "expires_at"})
        ttl_state = "TTL enabled now"
    else:
        ttl_state = "TTL already on expires_at"
    print("PASS dynamodb " + names.table + ": " + action + ", pk/sk strings, on-demand, "
          + ttl_state)
    return names.table


def ensure_log_group(logs, function: str) -> None:
    """A group with retention, so the worker's own log lines expire instead of growing."""
    name = "/aws/lambda/" + function
    try:
        logs.create_log_group(logGroupName=name)
        action = "created"
    except Exception as error:
        if client_error_code(error) != "ResourceAlreadyExistsException":
            raise
        action = "reused"
    # Retention is its own call: CreateLogGroup does not take it.
    logs.put_retention_policy(logGroupName=name, retentionInDays=LOG_RETENTION_DAYS)
    print("PASS logs " + name + ": " + action + ", " + str(LOG_RETENTION_DAYS)
          + " day retention")


# --------------------------------------------------------------------------- #
# Lambda and Step Functions
# --------------------------------------------------------------------------- #


def ensure_function(lam, name: str, role_arn: str, archive: Path, handler: str,
                    variables: dict, note: str) -> str:
    """Create the function, or update its code and then its configuration."""
    check_environment(variables, name)
    code = {"ZipFile": Path(archive).read_bytes()}
    config = {"Runtime": RUNTIME, "Handler": handler, "Role": role_arn,
              "Timeout": TIMEOUT_S, "MemorySize": MEMORY_MB,
              "Environment": {"Variables": variables}}
    try:
        lam.get_function(FunctionName=name)
    except Exception as error:
        if client_error_code(error) not in ("ResourceNotFoundException", "404"):
            raise
        retry(lambda: lam.create_function(FunctionName=name, Code=code,
                                          PackageType="Zip", **config), "lambda " + name)
        lam.get_waiter("function_active_v2").wait(FunctionName=name)
        action = "created"
    else:
        lam.update_function_code(FunctionName=name, **code)
        lam.get_waiter("function_updated_v2").wait(FunctionName=name)
        lam.update_function_configuration(FunctionName=name, **config)
        lam.get_waiter("function_updated_v2").wait(FunctionName=name)
        action = "updated"
    arn = lam.get_function(FunctionName=name)["Configuration"]["FunctionArn"]
    print("PASS lambda " + name + ": " + action + ", " + RUNTIME + ", " + handler + ", "
          + str(TIMEOUT_S) + "s, " + str(MEMORY_MB) + "MB, "
          + str(len(code["ZipFile"])) + " bytes, " + note)
    return arn


def ensure_state_machine(sfn, names, worker_arn: str, role_arn: str, bootstrap) -> str:
    """Create the Standard machine from the section 4 ASL, or update its definition."""
    text = bootstrap.definition(worker_arn)
    found = next((machine for machine in sfn.list_state_machines().get("stateMachines", [])
                  if machine["name"] == names.machine), None)
    if found is None:
        arn = retry(lambda: sfn.create_state_machine(
            name=names.machine, definition=text, roleArn=role_arn,
            type="STANDARD")["stateMachineArn"], "states " + names.machine)
        print("PASS step functions " + names.machine + ": created, Standard, 3 states, "
              "wired to " + worker_arn.split(":function:")[-1])
        return arn
    arn = found["stateMachineArn"]
    detail = sfn.describe_state_machine(stateMachineArn=arn)
    if json.loads(detail["definition"]) != json.loads(text):
        sfn.update_state_machine(stateMachineArn=arn, definition=text,
                                 roleArn=detail.get("roleArn") or role_arn)
        action = "definition updated"
    else:
        action = "already matches the ASL"
    print("PASS step functions " + names.machine + ": " + action + ", Standard, wired to "
          + worker_arn.split(":function:")[-1])
    return arn


# --------------------------------------------------------------------------- #
# API Gateway HTTP API
# --------------------------------------------------------------------------- #


def cors_configuration() -> dict:
    return {"AllowOrigins": list(CORS_ORIGINS),
            "AllowMethods": ["GET", "POST", "OPTIONS"],
            "AllowHeaders": list(CORS_HEADERS),
            "MaxAge": 600}


def ensure_http_api(apigw, lam, names, function_arn: str, region: str,
                    account: str) -> tuple:
    """$default route and stage, Lambda proxy at 2.0, permission, CORS for three origins."""
    cors = cors_configuration()
    found = next((api for api in apigw.get_apis().get("Items", [])
                  if api.get("Name") == names.http_api), None)
    if found is None:
        api_id = apigw.create_api(Name=names.http_api, ProtocolType="HTTP",
                                  CorsConfiguration=cors)["ApiId"]
        action = "created"
    else:
        api_id = found["ApiId"]
        # ProtocolType is create-only; an update carries the name and the CORS block.
        apigw.update_api(ApiId=api_id, Name=names.http_api, CorsConfiguration=cors)
        action = "updated"
    integration = next((item for item in apigw.get_integrations(
        ApiId=api_id).get("Items", []) if item.get("IntegrationUri") == function_arn), None)
    if integration is None:
        integration_id = apigw.create_integration(
            ApiId=api_id, IntegrationType="AWS_PROXY", IntegrationUri=function_arn,
            PayloadFormatVersion="2.0", IntegrationMethod="POST",
            TimeoutInMillis=INTEGRATION_TIMEOUT_MS)["IntegrationId"]
    else:
        integration_id = integration["IntegrationId"]
        apigw.update_integration(ApiId=api_id, IntegrationId=integration_id,
                                 IntegrationUri=function_arn,
                                 PayloadFormatVersion="2.0", IntegrationMethod="POST")
    if not any(route.get("RouteKey") == "$default"
               for route in apigw.get_routes(ApiId=api_id).get("Items", [])):
        apigw.create_route(ApiId=api_id, RouteKey="$default",
                           Target="integrations/" + integration_id,
                           AuthorizationType="NONE")
    stages = [stage.get("StageName") for stage in
              apigw.get_stages(ApiId=api_id).get("Items", [])]
    throttle = {"ThrottlingRateLimit": THROTTLE_RATE_LIMIT,
                "ThrottlingBurstLimit": THROTTLE_BURST_LIMIT}
    if "$default" in stages:
        apigw.update_stage(ApiId=api_id, StageName="$default", AutoDeploy=True,
                           DefaultRouteSettings=throttle)
    else:
        apigw.create_stage(ApiId=api_id, StageName="$default", AutoDeploy=True,
                           DefaultRouteSettings=throttle)
    source_arn = "arn:aws:execute-api:" + region + ":" + account + ":" + api_id + "/*"
    try:
        lam.add_permission(FunctionName=names.api, StatementId="apigateway-http-api",
                           Action="lambda:InvokeFunction",
                           Principal="apigateway.amazonaws.com", SourceArn=source_arn)
        permission = "added"
    except Exception as error:
        if client_error_code(error) != "ResourceConflictException":
            raise
        permission = "already present"
    url = "https://" + api_id + ".execute-api." + region + ".amazonaws.com"
    print("PASS apigateway " + names.http_api + ": " + action + ", $default route, "
          + "payload format 2.0, $default auto-deploy stage, CORS for "
          + str(len(CORS_ORIGINS)) + " origins, invoke permission " + permission)
    print("PASS apigateway url " + url)
    return api_id, url


# --------------------------------------------------------------------------- #
# Live verification
# --------------------------------------------------------------------------- #


def http_json(method: str, url: str, body=None, headers=None, timeout: int = 30) -> tuple:
    """One JSON request with stdlib only; a 4xx comes back as a status, not a crash."""
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = response.read().decode("utf-8")
            return response.status, _json_or_none(text), dict(response.headers)
    except urllib.error.HTTPError as error:
        return error.code, _json_or_none(error.read().decode("utf-8")), dict(error.headers)
    except urllib.error.URLError as error:
        # A fresh endpoint can refuse the first connection; the caller decides whether
        # that is fatal, so report it as status 0 with the reason attached.
        return 0, {"transport_error": str(error.reason)}, {}


def _json_or_none(text: str):
    try:
        return json.loads(text) if text.strip() else None
    except ValueError:
        return None


def header_value(headers: dict, name: str):
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return None


def await_api(base_url: str, timeout: float = 60.0) -> None:
    """A just-created HTTP API can answer 5xx or refuse for a few seconds."""
    deadline = time.time() + timeout
    while True:
        status, _, _ = http_json("GET", base_url + "/v1/health", timeout=10)
        if status == 200:
            return
        if time.time() >= deadline:
            raise SystemExit("verify: " + base_url + "/v1/health did not answer 200 within "
                             + str(int(timeout)) + "s (last status " + str(status) + ")")
        time.sleep(2)


def verify_health(base_url: str) -> dict:
    """The live health route: 200, AI off, workflow on, and CORS for the Pages origin."""
    status, body, headers = http_json("GET", base_url + "/v1/health",
                                      headers={"Origin": PAGE_ORIGIN})
    if status != 200:
        raise SystemExit("verify: /v1/health answered " + str(status) + ": "
                         + json.dumps(body)[:300])
    if not isinstance(body, dict) or body.get("ok") is not True or body.get("v") != 1:
        raise SystemExit("verify: /v1/health did not answer ok/v1: " + json.dumps(body)[:300])
    if body.get("ai_enabled") is not False:
        raise SystemExit("verify: ai_enabled is " + str(body.get("ai_enabled"))
                         + " and this deployment must run with AI off")
    if body.get("workflow_enabled") is not True:
        raise SystemExit("verify: workflow_enabled is "
                         + str(body.get("workflow_enabled"))
                         + " and the live API must start Step Functions")
    allowed = header_value(headers, "access-control-allow-origin")
    if allowed != PAGE_ORIGIN:
        raise SystemExit("verify: /v1/health answered without CORS for " + PAGE_ORIGIN
                         + " (Access-Control-Allow-Origin is " + str(allowed) + ")")
    print("PASS live /v1/health: 200, build=" + str(body.get("build")) + ", ai="
          + str(body.get("ai_enabled")) + ", workflow=" + str(body.get("workflow_enabled"))
          + ", evidence=" + str(body.get("evidence_enabled")) + ", CORS for " + PAGE_ORIGIN)
    return body


def verify_preflight(base_url: str) -> None:
    """A browser preflight reaches the Lambda through the $default route and is allowed."""
    status, _, headers = http_json(
        "OPTIONS", base_url + "/v1/imports",
        headers={"Origin": PAGE_ORIGIN, "Access-Control-Request-Method": "POST",
                 "Access-Control-Request-Headers": "content-type,x-solar-session,"
                                                   "idempotency-key"})
    allowed = header_value(headers, "access-control-allow-origin")
    if status not in (200, 204):
        raise SystemExit("verify: OPTIONS /v1/imports answered " + str(status))
    if allowed != PAGE_ORIGIN:
        raise SystemExit("verify: the preflight came back without CORS for " + PAGE_ORIGIN
                         + " (Access-Control-Allow-Origin is " + str(allowed) + ")")
    print("PASS live OPTIONS /v1/imports: " + str(status) + " with CORS for " + PAGE_ORIGIN)


def verify_fault_sim(base_url: str) -> dict:
    """A live preset run must show the persistent, unexplained gap the preset encodes."""
    body = {"v": 1, "source": {"kind": "preset", "preset_id": "fault-sim"},
            "save_evidence": False, "tariff_inr_kwh": None}
    status, result, _ = http_json("POST", base_url + "/v1/runs", body)
    if status != 200:
        raise SystemExit("verify: /v1/runs fault-sim answered " + str(status) + ": "
                         + json.dumps(result)[:300])
    days = (result or {}).get("history_days") or []
    gaps = [row for row in days
            if row.get("residual_fraction") is not None
            and float(row["residual_fraction"]) >= GAP_FRACTION]
    if len(gaps) < GAP_DAYS:
        raise SystemExit("verify: fault-sim returned " + str(len(gaps))
                         + " day(s) at or above a " + str(int(GAP_FRACTION * 100))
                         + "% unexplained gap, expected at least " + str(GAP_DAYS))
    action = ((result or {}).get("action") or {}).get("code")
    print("PASS live /v1/runs fault-sim: 200, " + str(len(days)) + " history days, "
          + str(len(gaps)) + " at or above a " + str(int(GAP_FRACTION * 100))
          + "% unexplained gap, action " + str(action))
    return result


def verify_worker_path(s3, sfn, names, machine: str, region: str, bootstrap,
                       session) -> None:
    """One real execution: staged PNG and PENDING row in, REFUSED and no object out.

    The store is built on the deploy session, the same profile that just created the
    table. boto3's default session knows nothing about ``--profile``, so a store built
    without it writes as whatever identity the environment happens to hold, or as
    nobody at all, and the first DynamoDB call fails for a reason that has nothing to
    do with the stack.
    """
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from backend.store import Store

    store = Store("dynamo", table_name=names.table, bucket=names.bucket, region=region,
                  session=session)
    bootstrap.verify_worker(s3, sfn, store, names.bucket, machine)


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def plan(args, names, archive: Path) -> None:
    print("live deploy plan for stage " + names.stage + " in " + args.region)
    print("  iam        " + ", ".join((names.worker_role, names.api_role, names.sfn_role)))
    print("  s3         " + names.bucket + " (private, SSE-S3, imports/ expires in 1 day)")
    print("  dynamodb   " + names.table + " (pk/sk strings, on-demand, TTL expires_at)")
    print("  lambda     " + names.worker + " and " + names.api + " (" + RUNTIME + ", "
          + str(TIMEOUT_S) + "s, " + str(MEMORY_MB) + "MB, AI_ENABLED=false)")
    print("  archive    " + archive.name + " (" + str(archive.stat().st_size) + " bytes)")
    print("  states     " + names.machine + " (Standard, from infra/import-state-machine.asl.json)")
    print("  apigateway " + names.http_api + " ($default route, payload format 2.0, CORS: "
          + ", ".join(CORS_ORIGINS) + ")")
    print("  worker env " + json.dumps(worker_environment(names), sort_keys=True))
    print("  api env    " + json.dumps(
        api_environment(names, "arn:aws:states:" + args.region + ":<account>:stateMachine:"
                        + names.machine), sort_keys=True))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Create or update the live Solar Clerk stack, then verify it.")
    parser.add_argument("--profile", default=None, help="named AWS CLI profile")
    parser.add_argument("--region", default=DEFAULT_REGION)
    parser.add_argument("--stage", default=DEFAULT_STAGE)
    parser.add_argument("--worker-zip", default=None,
                        help="use this pre-built archive instead of building one")
    parser.add_argument("--verify", action="store_true",
                        help="after deploying, prove the live API and one execution")
    parser.add_argument("--dry-run", action="store_true",
                        help="build and gate the archive, print the plan, no AWS calls")
    args = parser.parse_args(argv)

    refuse_localstack()
    bootstrap = load_sibling("bootstrap_aws")
    # Building here runs scripts/deploy.py's allowlist and 100 KB gate, so an oversized
    # archive stops the deploy before any AWS call.
    archive = bootstrap.worker_archive(args.worker_zip, args.stage)

    if args.dry_run:
        # The bucket hash needs the account id, so a dry run names the shape, not the id.
        plan(args, Names(args.stage, "<account>"), archive)
        print("dry run: nothing was created, and AWS was never called")
        return 0

    try:
        import boto3   # only a real deploy needs the SDK
    except ImportError:
        raise SystemExit("boto3 is required for a live deploy (--dry-run is offline)") from None

    session = boto3.session.Session(profile_name=args.profile, region_name=args.region)
    account = str(session.client("sts").get_caller_identity()["Account"])
    names = Names(args.stage, account)
    plan(args, names, archive)

    iam = session.client("iam")
    s3 = session.client("s3")
    ddb = session.client("dynamodb")
    lam = session.client("lambda")
    sfn = session.client("stepfunctions")
    logs = session.client("logs")
    apigw = session.client("apigatewayv2")

    roles = ensure_roles(iam, names, args.region, account)
    ensure_bucket(s3, names, args.region, bootstrap)
    ensure_table(ddb, names)
    ensure_log_group(logs, names.worker)
    ensure_log_group(logs, names.api)
    worker_arn = ensure_function(lam, names.worker, roles["worker"], archive, WORKER_HANDLER,
                                 worker_environment(names), "AI off, gate only")
    expected = worker_function_arn(args.region, account, names)
    if worker_arn != expected:
        raise SystemExit("lambda " + names.worker + " came back as " + worker_arn
                         + ", not the ARN the state machine role names: " + expected)
    machine = ensure_state_machine(sfn, names, worker_arn, roles["sfn"], bootstrap)
    api_arn = ensure_function(lam, names.api, roles["api"], archive, API_HANDLER,
                              api_environment(names, machine), "workflow on, AI off")
    _, base_url = ensure_http_api(apigw, lam, names, api_arn, args.region, account)

    if args.verify:
        await_api(base_url)
        verify_health(base_url)
        verify_preflight(base_url)
        verify_fault_sim(base_url)
        verify_worker_path(s3, sfn, names, machine, args.region, bootstrap, session)

    print("\nPASS live stack ready in " + args.region + " with AI off")
    print("LIVE_API_URL=" + base_url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
