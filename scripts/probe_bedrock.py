"""Find which Bedrock model this account can actually call, in the region you deploy to.

Run from the repo root:
    py -3.12 scripts\\probe_bedrock.py
    py -3.12 scripts\\probe_bedrock.py ap-south-1

It asks AWS what exists instead of guessing model IDs, then tries each candidate
with a ten token Converse call and prints PASS or the exact error. Read-only.
"""
from __future__ import annotations

import os
import sys

import boto3
from botocore.exceptions import ClientError

REGION = sys.argv[1] if len(sys.argv) > 1 else "ap-south-1"
PROFILE = os.environ.get("AWS_PROFILE") or "solar-clerk"

session = boto3.Session(profile_name=PROFILE, region_name=REGION)
bedrock = session.client("bedrock")
runtime = session.client("bedrock-runtime")

print("account :", session.client("sts").get_caller_identity()["Account"])
print("region  :", REGION)
print()

print("--- models listed as ACTIVE that support on-demand or inference profiles ---")
candidates = []
try:
    models = bedrock.list_foundation_models(byOutputModality="TEXT")["modelSummaries"]
except ClientError as error:
    print("could not list foundation models:", error.response["Error"])
    models = []
for model in models:
    if model.get("modelLifecycle", {}).get("status") != "ACTIVE":
        continue
    kinds = model.get("inferenceTypesSupported", [])
    if not kinds:
        continue
    print(f'{model["modelId"]:<55} {model.get("providerName",""):<12} {",".join(kinds)}')
    if "ON_DEMAND" in kinds:
        candidates.append(model["modelId"])

print()
print("--- inference profiles ---")
profiles = []
try:
    for profile in bedrock.list_inference_profiles()["inferenceProfileSummaries"]:
        if profile.get("status") != "ACTIVE":
            continue
        print(f'{profile["inferenceProfileId"]:<55} {profile.get("type","")}')
        profiles.append(profile["inferenceProfileId"])
except ClientError as error:
    print("could not list inference profiles:", error.response["Error"])

print()
print("--- converse probe ---")
for model_id in candidates + profiles:
    try:
        reply = runtime.converse(
            modelId=model_id,
            messages=[{"role": "user", "content": [{"text": "Reply with only OK."}]}],
            inferenceConfig={"maxTokens": 10},
        )
        text = reply["output"]["message"]["content"][0].get("text", "").strip()
        print(f"PASS {model_id:<55} {text!r}")
    except ClientError as error:
        code = error.response["Error"].get("Code", "?")
        message = error.response["Error"].get("Message", "")[:140]
        print(f"FAIL {model_id:<55} {code} | {message}")
    except Exception as error:
        print(f"FAIL {model_id:<55} {type(error).__name__} | {error}")
