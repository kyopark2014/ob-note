#!/usr/bin/env python3
"""Update the meeting-log Lambda, DynamoDB access, and Transcribe completion rule."""

from __future__ import annotations

import json
import time
import zipfile
from io import BytesIO
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
REGION = str(CONFIG.get("region") or "us-west-2")
ACCOUNT = str(CONFIG["accountId"])
TABLE = str(CONFIG.get("dynamodb_table") or "ob-note")
BUCKET = str(CONFIG["s3_bucket"])
FUNCTION = "lambda-api-meeting-log"
ROLE = "lambda-api-meeting-log-role"
RULE = "meeting-log-transcribe-complete"


def _zip_bytes() -> bytes:
    buf = BytesIO()
    source = ROOT / "lambda-meeting-log" / "lambda_function.py"
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(source, arcname="lambda_function.py")
    return buf.getvalue()


def ensure_iam(iam) -> None:
    iam.put_role_policy(
        RoleName=ROLE,
        PolicyName="meeting-log-dynamodb-jobs",
        PolicyDocument=json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Sid": "MeetingJobsTable",
                        "Effect": "Allow",
                        "Action": [
                            "dynamodb:GetItem",
                            "dynamodb:PutItem",
                            "dynamodb:UpdateItem",
                            "dynamodb:Query",
                        ],
                        "Resource": [
                            f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/{TABLE}",
                        ],
                    }
                ],
            }
        ),
    )
    iam.put_role_policy(
        RoleName=ROLE,
        PolicyName="meeting-log-s3-audio",
        PolicyDocument=json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Sid": "MeetingAudioBucket",
                        "Effect": "Allow",
                        "Action": [
                            "s3:PutObject",
                            "s3:GetObject",
                            "s3:AbortMultipartUpload",
                        ],
                        "Resource": [
                            f"arn:aws:s3:::{BUCKET}/*/meeting-log/incoming/*",
                            f"arn:aws:s3:::{BUCKET}/*/meeting-log/results/*",
                        ],
                    }
                ],
            }
        ),
    )


def ensure_lambda(lam) -> None:
    lam.update_function_code(FunctionName=FUNCTION, ZipFile=_zip_bytes(), Publish=False)
    for _ in range(30):
        cfg = lam.get_function_configuration(FunctionName=FUNCTION)
        if cfg.get("LastUpdateStatus") in {None, "Successful"}:
            break
        if cfg.get("LastUpdateStatus") == "Failed":
            raise RuntimeError(cfg.get("LastUpdateStatusReason") or "Lambda update failed")
        time.sleep(2)
    env = dict((cfg.get("Environment") or {}).get("Variables") or {})
    env["DYNAMODB_TABLE"] = TABLE
    env["BUCKET_NAME"] = BUCKET
    lam.update_function_configuration(
        FunctionName=FUNCTION,
        Environment={"Variables": env},
        Timeout=60,
    )
    for _ in range(30):
        cfg = lam.get_function_configuration(FunctionName=FUNCTION)
        if cfg.get("LastUpdateStatus") in {None, "Successful"}:
            return
        if cfg.get("LastUpdateStatus") == "Failed":
            raise RuntimeError(cfg.get("LastUpdateStatusReason") or "Lambda config failed")
        time.sleep(2)


def ensure_event_rule(events, lam) -> None:
    events.put_rule(
        Name=RULE,
        EventPattern=json.dumps(
            {
                "source": ["aws.transcribe"],
                "detail-type": ["Transcribe Job State Change"],
                "detail": {"TranscriptionJobStatus": ["COMPLETED", "FAILED"]},
            }
        ),
        State="ENABLED",
        Description="Persist meeting-log Transcribe results to DynamoDB",
    )
    arn = lam.get_function(FunctionName=FUNCTION)["Configuration"]["FunctionArn"]
    events.put_targets(
        Rule=RULE,
        Targets=[{"Id": "meeting-log-lambda", "Arn": arn}],
    )
    try:
        lam.add_permission(
            FunctionName=FUNCTION,
            StatementId="meeting-log-transcribe-events",
            Action="lambda:InvokeFunction",
            Principal="events.amazonaws.com",
            SourceArn=f"arn:aws:events:{REGION}:{ACCOUNT}:rule/{RULE}",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceConflictException":
            raise


def main() -> int:
    session = boto3.Session(region_name=REGION)
    ensure_iam(session.client("iam"))
    lam = session.client("lambda")
    ensure_lambda(lam)
    ensure_event_rule(session.client("events"), lam)
    print(f"updated {FUNCTION} table={TABLE} rule={RULE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
