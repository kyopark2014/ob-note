"""Meeting-log batch jobs persist status/results in DynamoDB for reconnect."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import boto3
import pytest

from tests.conftest import BUCKET, TABLE, USER

ROOT = Path(__file__).resolve().parent.parent
LAMBDA_DIR = ROOT / "lambda-meeting-log"
OTHER = "other@example.com"


@pytest.fixture()
def meeting_lambda(aws, monkeypatch):
    monkeypatch.setenv("BUCKET_NAME", BUCKET)
    monkeypatch.setenv("DYNAMODB_TABLE", TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    if str(LAMBDA_DIR) not in sys.path:
        sys.path.insert(0, str(LAMBDA_DIR))
    import lambda_function

    module = importlib.reload(lambda_function)
    module.reset_clients()

    class FakeTranscribe:
        def __init__(self) -> None:
            self.jobs: dict[str, dict] = {}

        def start_transcription_job(self, **kwargs):
            name = kwargs["TranscriptionJobName"]
            media = kwargs["Media"]["MediaFileUri"]
            self.jobs[name] = {
                "TranscriptionJobName": name,
                "TranscriptionJobStatus": "IN_PROGRESS",
                "Media": {"MediaFileUri": media},
            }
            return {"TranscriptionJob": self.jobs[name]}

        def get_transcription_job(self, TranscriptionJobName):
            job = self.jobs.get(TranscriptionJobName)
            if not job:
                raise RuntimeError("missing job")
            return {"TranscriptionJob": job}

        def list_transcription_jobs(self, **kwargs):
            return {"TranscriptionJobSummaries": list(self.jobs.values())}

    fake = FakeTranscribe()
    monkeypatch.setattr(module, "transcribe", lambda: fake)
    module._fake_transcribe = fake
    yield module
    module.reset_clients()


def _event(method: str, path: str, user_id: str, body: dict | None = None) -> dict:
    return {
        "rawPath": path,
        "requestContext": {"http": {"method": method}},
        "queryStringParameters": {},
        "body": json.dumps(body) if body is not None else "",
        "obUserId": user_id,
    }


def _body(resp: dict) -> dict:
    return json.loads(resp["body"])


def test_batch_start_persists_in_progress_job(meeting_lambda):
    key = f"{USER.lower()}/meeting-log/incoming/abc.wav"
    resp = meeting_lambda.lambda_handler(
        _event(
            "POST",
            "/batch-transcribe",
            USER,
            {"key": key, "segmentOffset": 12.5},
        ),
        None,
    )
    assert resp["statusCode"] == 200
    started = _body(resp)
    job_name = started["jobName"]
    assert started["status"] == "IN_PROGRESS"
    assert started["segmentOffset"] == 12.5

    item = boto3.resource("dynamodb", region_name="us-west-2").Table(TABLE).get_item(
        Key={"pk": f"USER#{USER}", "sk": f"MEETING#JOB#{job_name}"}
    )["Item"]
    assert item["status"] == "IN_PROGRESS"
    assert item["audioKey"] == key
    assert float(item["segmentOffset"]) == 12.5

    owner = boto3.resource("dynamodb", region_name="us-west-2").Table(TABLE).get_item(
        Key={"pk": f"MEETINGJOB#{job_name}", "sk": "OWNER"}
    )["Item"]
    assert owner["userId"] == USER


def test_completed_job_is_saved_and_served_from_dynamodb(meeting_lambda, monkeypatch):
    key = f"{USER.lower()}/meeting-log/incoming/done.wav"
    started = _body(
        meeting_lambda.lambda_handler(
            _event("POST", "/batch-transcribe", USER, {"key": key, "segmentOffset": 3}),
            None,
        )
    )
    job_name = started["jobName"]
    meeting_lambda._fake_transcribe.jobs[job_name]["TranscriptionJobStatus"] = "COMPLETED"
    meeting_lambda._fake_transcribe.jobs[job_name]["Transcript"] = {
        "TranscriptFileUri": "https://example.invalid/transcript.json"
    }
    monkeypatch.setattr(
        meeting_lambda,
        "_download_transcript",
        lambda _uri: {
            "results": {
                "transcripts": [{"transcript": "안녕하세요"}],
                "items": [
                    {
                        "speaker_label": "spk_0",
                        "start_time": "0.4",
                        "type": "pronunciation",
                        "alternatives": [{"content": "안녕하세요"}],
                    }
                ],
            }
        },
    )

    first = _body(
        meeting_lambda.lambda_handler(_event("GET", f"/batch-job/{job_name}", USER), None)
    )
    assert first["status"] == "COMPLETED"
    assert first["entries"][0]["text"] == "안녕하세요"
    assert first["segmentOffset"] == 3

    item = boto3.resource("dynamodb", region_name="us-west-2").Table(TABLE).get_item(
        Key={"pk": f"USER#{USER}", "sk": f"MEETING#JOB#{job_name}"}
    )["Item"]
    assert item["status"] == "COMPLETED"
    assert "안녕하세요" in item["entriesJson"]

    def boom(_uri):
        raise AssertionError("cached DynamoDB result should be reused")

    monkeypatch.setattr(meeting_lambda, "_download_transcript", boom)
    meeting_lambda._fake_transcribe.jobs.clear()
    cached = _body(
        meeting_lambda.lambda_handler(_event("GET", f"/batch-job/{job_name}", USER), None)
    )
    assert cached["status"] == "COMPLETED"
    assert cached["entries"][0]["text"] == "안녕하세요"


def test_transcribe_event_saves_result_while_client_is_offline(meeting_lambda, monkeypatch):
    key = f"{USER.lower()}/meeting-log/incoming/offline.wav"
    started = _body(
        meeting_lambda.lambda_handler(
            _event("POST", "/batch-transcribe", USER, {"key": key}),
            None,
        )
    )
    job_name = started["jobName"]
    meeting_lambda._fake_transcribe.jobs[job_name]["TranscriptionJobStatus"] = "COMPLETED"
    meeting_lambda._fake_transcribe.jobs[job_name]["Transcript"] = {
        "TranscriptFileUri": "https://example.invalid/transcript.json"
    }
    monkeypatch.setattr(
        meeting_lambda,
        "_download_transcript",
        lambda _uri: {
            "results": {
                "transcripts": [{"transcript": "재연결"}],
                "items": [
                    {
                        "speaker_label": "spk_1",
                        "start_time": "1.0",
                        "type": "pronunciation",
                        "alternatives": [{"content": "재연결"}],
                    }
                ],
            }
        },
    )

    event_resp = meeting_lambda.lambda_handler(
        {
            "source": "aws.transcribe",
            "detail-type": "Transcribe Job State Change",
            "detail": {
                "TranscriptionJobName": job_name,
                "TranscriptionJobStatus": "COMPLETED",
            },
        },
        None,
    )
    assert event_resp["statusCode"] == 200

    listed = _body(
        meeting_lambda.lambda_handler(_event("GET", "/batch-jobs", USER), None)
    )
    assert listed["jobs"][0]["jobName"] == job_name
    assert listed["jobs"][0]["status"] == "COMPLETED"

    other = meeting_lambda.lambda_handler(
        _event("GET", f"/batch-job/{job_name}", OTHER), None
    )
    assert other["statusCode"] == 404


def test_other_user_cannot_read_saved_job(meeting_lambda):
    key = f"{USER.lower()}/meeting-log/incoming/secret.wav"
    started = _body(
        meeting_lambda.lambda_handler(
            _event("POST", "/batch-transcribe", USER, {"key": key}),
            None,
        )
    )
    resp = meeting_lambda.lambda_handler(
        _event("GET", f"/batch-job/{started['jobName']}", OTHER), None
    )
    assert resp["statusCode"] == 404
