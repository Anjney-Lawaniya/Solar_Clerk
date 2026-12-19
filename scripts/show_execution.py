"""Print what a Solar Clerk LocalStack Step Functions execution actually did.

Usage, from the repo root:
    py -3.12 scripts\\show_execution.py
    py -3.12 scripts\\show_execution.py arn:aws:states:...

Read-only. It reads the newest execution of solar-clerk-import-demo unless you pass an ARN.
"""
from __future__ import annotations

import json
import sys

import boto3

ENDPOINT = "http://localhost:4566"
REGION = "ap-south-1"
STATE_MACHINE = f"arn:aws:states:{REGION}:000000000000:stateMachine:solar-clerk-import-demo"

client = boto3.client(
    "stepfunctions",
    endpoint_url=ENDPOINT,
    region_name=REGION,
    aws_access_key_id="test",
    aws_secret_access_key="test",
)

arn = sys.argv[1] if len(sys.argv) > 1 else None
if not arn:
    runs = client.list_executions(stateMachineArn=STATE_MACHINE, maxResults=5)["executions"]
    if not runs:
        print("no executions found for", STATE_MACHINE)
        raise SystemExit(1)
    arn = runs[0]["executionArn"]

print("execution:", arn)
described = client.describe_execution(executionArn=arn)
print("status   :", described["status"])
print("error    :", described.get("error"))
print("cause    :", described.get("cause"))
print("started  :", described.get("startDate"))
print("stopped  :", described.get("stopDate"))
print()

print("--- history ---")
history = client.get_execution_history(executionArn=arn, maxResults=1000)["events"]
if not history:
    print("(no events yet: the execution may still be starting, or the state machine never entered a state)")
for event in history:
    kind = event["type"]
    name = ""
    for key in ("stateEnteredEventDetails", "stateExitedEventDetails"):
        if key in event:
            name = event[key].get("name", "")
    extra = ""
    for key in ("executionFailedEventDetails", "executionSucceededEventDetails",
                "lambdaFunctionFailedEventDetails", "taskFailedEventDetails",
                "taskSucceededEventDetails", "executionStartedEventDetails"):
        if key in event:
            extra = json.dumps(event[key])[:500]
    print(f'{event["id"]:>4} {event["timestamp"]} {kind:<34} {name:<20} {extra}')

print()
print("--- dynamodb rows for this import ---")
try:
    dynamo = boto3.client("dynamodb", endpoint_url=ENDPOINT, region_name=REGION,
                          aws_access_key_id="test", aws_secret_access_key="test")
    table = "solar-clerk-demo"
    scan = dynamo.scan(TableName=table, Limit=20)
    if not scan.get("Items"):
        print("(table is empty)")
    for item in scan.get("Items", []):
        print(json.dumps({k: list(v.values())[0] for k, v in item.items()}, default=str)[:400])
except Exception as error:  # noqa: BLE001 - diagnostic only
    print("could not scan the table:", type(error).__name__, error)
