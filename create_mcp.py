#!/usr/bin/env python3
"""Deploy MCP packages as AgentCore Runtimes (MCP protocol, IAM auth).

Unlike harness-work (Gateway + Runtime target), this script only creates the
Runtime MCP endpoint. Other apps connect with SigV4 to the Runtime URL.

Usage:
  python create_mcp.py                      # use-vault (default)
  python create_mcp.py --target search-note
  python create_mcp.py --target all
"""

from __future__ import annotations

import base64
import json
import logging
import os
import secrets as py_secrets
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import boto3
from botocore.exceptions import ClientError, NoCredentialsError

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("ob-note-create-mcp")

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
VAULT_AGENT_SECRET = "ob-note/vault-agent-token"


@dataclass(frozen=True)
class McpTarget:
    """One Streamable-HTTP MCP package under MCP/<dir>."""

    key: str  # CLI / logical name: use-vault | search-note
    dir_name: str  # MCP/<dir_name>
    runtime_prefix: str  # ECR / Agent Runtime base name (see runtime_name)
    role_slug: str  # IAM role fragment, e.g. use-vault-mcp
    description: str
    config_prefix: str  # config.json key prefix, e.g. use_vault_mcp


TARGETS: dict[str, McpTarget] = {
    "use-vault": McpTarget(
        key="use-vault",
        dir_name="use-vault",
        runtime_prefix="use_vault",
        role_slug="use-vault-mcp",
        description="ob-note use-vault Streamable HTTP MCP",
        config_prefix="use_vault_mcp",
    ),
    "search-note": McpTarget(
        key="search-note",
        dir_name="search-note",
        runtime_prefix="search_note",
        role_slug="search-note-mcp",
        description="ob-note search-note Streamable HTTP MCP (Notes graph query)",
        config_prefix="search_note_mcp",
    ),
}


def load_config() -> dict[str, Any]:
    if not CONFIG_PATH.is_file():
        raise SystemExit(f"Missing {CONFIG_PATH} — run installer.py first")
    data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SystemExit("config.json must be an object")
    return data


def save_config(cfg: dict[str, Any]) -> None:
    CONFIG_PATH.write_text(
        json.dumps(cfg, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _project_name(cfg: dict[str, Any]) -> str:
    return (cfg.get("projectName") or "ob-note").strip() or "ob-note"


def _region(cfg: dict[str, Any]) -> str:
    return (
        os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or cfg.get("region")
        or "us-west-2"
    )


def _sharing_url(cfg: dict[str, Any]) -> str:
    return (
        (cfg.get("sharing_url") or "").strip()
        or (
            f"https://{(cfg.get('custom_domain') or 'vault.my-agentic-ai.click').strip()}"
        )
    ).rstrip("/")


def runtime_name(target: McpTarget, project: str) -> str:
    """ECR / Agent Runtime name (hyphens → underscores).

    use-vault / search-note use fixed names (``use_vault``, ``search_note``);
    other targets keep ``{prefix}_of_{project}``.
    """
    if target.key in ("use-vault", "search-note"):
        return target.runtime_prefix.replace("-", "_")
    return f"{target.runtime_prefix}_of_{project}".replace("-", "_")


def mcp_dir(target: McpTarget) -> Path:
    return ROOT / "MCP" / target.dir_name


def mcp_config_path(target: McpTarget) -> Path:
    return mcp_dir(target) / "config.json"


def mcp_runtime_url(agent_runtime_arn: str, region: str) -> str:
    """Streamable-HTTP MCP endpoint for an IAM-auth AgentCore Runtime."""
    encoded = agent_runtime_arn.replace(":", "%3A").replace("/", "%2F")
    return (
        f"https://bedrock-agentcore.{region}.amazonaws.com/runtimes/"
        f"{encoded}/invocations?qualifier=DEFAULT"
    )


def ensure_vault_agent_token(sm, project: str) -> str:
    """Create or reuse vault-agent-token; return secret ARN."""
    secret_id = f"{project}/vault-agent-token"
    try:
        return sm.describe_secret(SecretId=secret_id)["ARN"]
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceNotFoundException":
            raise
    value = py_secrets.token_urlsafe(32)
    resp = sm.create_secret(
        Name=secret_id,
        SecretString=value,
        Description="HMAC token for MCP runtimes → ob-note vault API auth",
        Tags=[
            {"Key": "Name", "Value": secret_id},
            {"Key": "Project", "Value": project},
        ],
    )
    logger.info("Created secret %s", secret_id)
    return resp["ARN"]


def create_iam_role(
    iam,
    role_name: str,
    assume_role_policy: dict,
    description: str,
) -> tuple[str, bool]:
    try:
        response = iam.create_role(
            RoleName=role_name,
            AssumeRolePolicyDocument=json.dumps(assume_role_policy),
            Description=description,
        )
        logger.info("Created IAM role %s", role_name)
        return response["Role"]["Arn"], True
    except ClientError as e:
        if e.response["Error"]["Code"] != "EntityAlreadyExists":
            raise
        logger.info("IAM role exists: %s", role_name)
        response = iam.get_role(RoleName=role_name)
        iam.update_assume_role_policy(
            RoleName=role_name,
            PolicyDocument=json.dumps(assume_role_policy),
        )
        return response["Role"]["Arn"], False


def attach_inline_policy(iam, role_name: str, policy_name: str, policy: dict) -> None:
    iam.put_role_policy(
        RoleName=role_name,
        PolicyName=policy_name[:128],
        PolicyDocument=json.dumps(policy),
    )


def create_mcp_runtime_role(
    iam,
    target: McpTarget,
    *,
    account_id: str,
    region: str,
    project: str,
    s3_bucket: str,
) -> str:
    role_name = f"role-{target.role_slug}-for-{project}-{region}"
    if len(role_name) > 64:
        short = target.role_slug.replace("-mcp", "")[:12]
        role_name = f"role-{short}-mcp-{project[:20]}-{region}"[:64]

    assume_role_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "bedrock-agentcore.amazonaws.com"},
                "Action": "sts:AssumeRole",
            },
            {
                "Effect": "Allow",
                "Principal": {"AWS": f"arn:aws:iam::{account_id}:root"},
                "Action": "sts:AssumeRole",
            },
        ],
    }
    role_arn, _ = create_iam_role(
        iam,
        role_name,
        assume_role_policy,
        description=f"Execution role for {target.key} MCP AgentCore Runtime",
    )

    secret_arn = (
        f"arn:aws:secretsmanager:{region}:{account_id}:secret:{project}/vault-agent-token*"
    )
    statements: list[dict[str, Any]] = [
        {
            "Sid": "SecretsVaultAgentToken",
            "Effect": "Allow",
            "Action": [
                "secretsmanager:GetSecretValue",
                "secretsmanager:DescribeSecret",
            ],
            "Resource": [secret_arn],
        },
        {
            "Sid": "EcrPull",
            "Effect": "Allow",
            "Action": [
                "ecr:GetAuthorizationToken",
                "ecr:BatchGetImage",
                "ecr:GetDownloadUrlForLayer",
                "ecr:BatchCheckLayerAvailability",
                "ecr:DescribeImages",
                "ecr:DescribeRepositories",
            ],
            "Resource": ["*"],
        },
        {
            "Sid": "CloudWatchLogs",
            "Effect": "Allow",
            "Action": [
                "logs:CreateLogGroup",
                "logs:CreateLogStream",
                "logs:PutLogEvents",
                "logs:DescribeLogGroups",
                "logs:DescribeLogStreams",
            ],
            "Resource": [
                f"arn:aws:logs:{region}:{account_id}:log-group:/aws/bedrock-agentcore/*",
                f"arn:aws:logs:{region}:{account_id}:log-group:/aws/bedrock-agentcore/*:log-stream:*",
            ],
        },
        {
            "Sid": "CloudWatchMetrics",
            "Effect": "Allow",
            "Action": [
                "cloudwatch:PutMetricData",
                "xray:PutTraceSegments",
                "xray:PutTelemetryRecords",
            ],
            "Resource": ["*"],
        },
    ]
    if s3_bucket:
        statements.append(
            {
                "Sid": "OptionalConfigRead",
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:ListBucket"],
                "Resource": [
                    f"arn:aws:s3:::{s3_bucket}",
                    f"arn:aws:s3:::{s3_bucket}/skills/*",
                ],
            }
        )

    attach_inline_policy(
        iam,
        role_name,
        f"{target.role_slug}-inline-for-{project}"[:128],
        {"Version": "2012-10-17", "Statement": statements},
    )
    logger.info("%s MCP Runtime role ready: %s", target.key, role_arn)
    return role_arn


# Backward-compatible alias used by installer / older callers
def create_use_vault_mcp_role(
    iam,
    *,
    account_id: str,
    region: str,
    project: str,
    s3_bucket: str,
) -> str:
    return create_mcp_runtime_role(
        iam,
        TARGETS["use-vault"],
        account_id=account_id,
        region=region,
        project=project,
        s3_bucket=s3_bucket,
    )


def ensure_ecr_repository(ecr, repository_name: str) -> None:
    try:
        ecr.describe_repositories(repositoryNames=[repository_name])
        logger.info("ECR repository exists: %s", repository_name)
    except ClientError as e:
        if e.response["Error"]["Code"] != "RepositoryNotFoundException":
            raise
        logger.info("Creating ECR repository: %s", repository_name)
        ecr.create_repository(repositoryName=repository_name)


def docker_ecr_login(ecr, account_id: str, region: str) -> None:
    token = ecr.get_authorization_token()["authorizationData"][0]["authorizationToken"]
    username, password = base64.b64decode(token).decode("utf-8").split(":")
    registry = f"{account_id}.dkr.ecr.{region}.amazonaws.com"
    process = subprocess.Popen(
        ["docker", "login", "--username", username, "--password-stdin", registry],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    _, stderr = process.communicate(input=password)
    if process.returncode != 0:
        raise RuntimeError(f"Docker ECR login failed: {stderr}")


def run_docker(cmd: list[str], description: str) -> None:
    logger.info("%s: %s", description, " ".join(cmd))
    subprocess.run(cmd, check=True)


def push_mcp_image(
    target: McpTarget,
    *,
    account_id: str,
    region: str,
    project: str,
) -> tuple[str, str]:
    package_dir = mcp_dir(target)
    if not shutil.which("docker"):
        raise RuntimeError(f"docker is required to build the {target.key} MCP image")
    if not package_dir.is_dir():
        raise RuntimeError(f"MCP directory not found: {package_dir}")

    ecr = boto3.client("ecr", region_name=region)
    repository = runtime_name(target, project)
    image_tag = datetime.now().strftime("%Y%m%d%H%M%S")
    local_tag = f"{repository}:{image_tag}"
    ecr_uri = f"{account_id}.dkr.ecr.{region}.amazonaws.com/{repository}:{image_tag}"

    ensure_ecr_repository(ecr, repository)
    docker_ecr_login(ecr, account_id, region)
    run_docker(
        [
            "docker",
            "build",
            "--no-cache",
            "--platform",
            "linux/arm64",
            "--provenance=false",
            "--sbom=false",
            "-t",
            local_tag,
            str(package_dir),
        ],
        f"Building {target.key} Docker image",
    )
    run_docker(["docker", "tag", local_tag, ecr_uri], "Tagging for ECR")
    run_docker(["docker", "push", ecr_uri], "Pushing to ECR")
    logger.info("Pushed %s MCP image: %s", target.key, ecr_uri)
    return repository, image_tag


def push_use_vault_mcp_image(
    *,
    account_id: str,
    region: str,
    project: str,
) -> tuple[str, str]:
    return push_mcp_image(
        TARGETS["use-vault"],
        account_id=account_id,
        region=region,
        project=project,
    )


def find_agent_runtime_by_name(control, name: str) -> Optional[dict]:
    next_token = None
    while True:
        kwargs: dict[str, Any] = {}
        if next_token:
            kwargs["nextToken"] = next_token
        response = control.list_agent_runtimes(**kwargs)
        for item in response.get("agentRuntimes", []):
            if item.get("agentRuntimeName") == name:
                return item
        next_token = response.get("nextToken")
        if not next_token:
            return None


def jwt_authorizer_configuration(cfg: dict[str, Any]) -> dict[str, Any]:
    """Inbound CUSTOM_JWT authorizer for agentic-work's Cognito user pool (ID tokens)."""
    pool = (cfg.get("cognito_user_pool_id") or "").strip()
    region = (cfg.get("cognito_region") or cfg.get("region") or "us-west-2").strip()
    audiences = [str(x).strip() for x in (cfg.get("cognito_allowed_client_ids") or []) if str(x).strip()]
    if not audiences and (cfg.get("cognito_client_id") or "").strip():
        audiences = [cfg["cognito_client_id"].strip()]
    if not pool or not audiences:
        raise SystemExit(
            "cognito_user_pool_id / cognito_client_id missing in config.json "
            "(run agentic-work/installer.py first)"
        )
    return {
        "customJWTAuthorizer": {
            "discoveryUrl": (
                f"https://cognito-idp.{region}.amazonaws.com/{pool}"
                "/.well-known/openid-configuration"
            ),
            "allowedAudience": audiences,
        }
    }


def create_or_update_mcp_runtime(
    control,
    target: McpTarget,
    *,
    account_id: str,
    region: str,
    project: str,
    role_arn: str,
    repository: str,
    image_tag: str,
    ob_docs_url: str,
) -> dict[str, str]:
    name = repository
    container_uri = (
        f"{account_id}.dkr.ecr.{region}.amazonaws.com/{repository}:{image_tag}"
    )
    env_vars = {
        "AWS_REGION": region,
        "AWS_DEFAULT_REGION": region,
        "PROJECT_NAME": project,
        "OB_DOCS_URL": ob_docs_url.rstrip("/"),
        "SHARING_URL": ob_docs_url.rstrip("/"),
    }
    # Inbound auth is CUSTOM_JWT (agentic-work's Cognito); the caller's Bearer ID
    # token is forwarded to the vault API, which verifies it again.
    request_header_configuration = {"requestHeaderAllowlist": ["Authorization"]}
    authorizer_configuration = jwt_authorizer_configuration(load_config())

    existing = find_agent_runtime_by_name(control, name)
    if existing:
        runtime_id = existing["agentRuntimeId"]
        logger.info("Updating existing runtime: %s (%s)", name, runtime_id)
        # AgentCore refuses authorizerConfiguration changes while a policy is attached.
        remove_runtime_resource_policy(control, existing["agentRuntimeArn"])
        response = control.update_agent_runtime(
            agentRuntimeId=runtime_id,
            description=target.description,
            agentRuntimeArtifact={
                "containerConfiguration": {"containerUri": container_uri}
            },
            roleArn=role_arn,
            networkConfiguration={"networkMode": "PUBLIC"},
            protocolConfiguration={"serverProtocol": "MCP"},
            authorizerConfiguration=authorizer_configuration,
            requestHeaderConfiguration=request_header_configuration,
            environmentVariables=env_vars,
            platformVersion="V2",
        )
        agent_runtime_arn = response["agentRuntimeArn"]
    else:
        logger.info("Creating runtime: %s", name)
        response = control.create_agent_runtime(
            agentRuntimeName=name,
            description=target.description,
            agentRuntimeArtifact={
                "containerConfiguration": {"containerUri": container_uri}
            },
            networkConfiguration={"networkMode": "PUBLIC"},
            roleArn=role_arn,
            protocolConfiguration={"serverProtocol": "MCP"},
            authorizerConfiguration=authorizer_configuration,
            requestHeaderConfiguration=request_header_configuration,
            environmentVariables=env_vars,
            platformVersion="V2",
        )
        agent_runtime_arn = response["agentRuntimeArn"]

    url = mcp_runtime_url(agent_runtime_arn, region)
    logger.info("%s MCP Runtime: %s", target.key, agent_runtime_arn)
    logger.info("MCP URL: %s", url)
    return {
        "agent_runtime_arn": agent_runtime_arn,
        "mcp_url": url,
        "ecr_repository": repository,
        "latest_image_tag": image_tag,
        "agent_runtime_role": role_arn,
    }


def create_or_update_use_vault_mcp_runtime(
    control,
    *,
    account_id: str,
    region: str,
    project: str,
    role_arn: str,
    repository: str,
    image_tag: str,
    ob_docs_url: str,
) -> dict[str, str]:
    info = create_or_update_mcp_runtime(
        control,
        TARGETS["use-vault"],
        account_id=account_id,
        region=region,
        project=project,
        role_arn=role_arn,
        repository=repository,
        image_tag=image_tag,
        ob_docs_url=ob_docs_url,
    )
    # Preserve legacy key name for callers expecting use_vault_mcp_url
    return {
        "agent_runtime_arn": info["agent_runtime_arn"],
        "use_vault_mcp_url": info["mcp_url"],
        "ecr_repository": info["ecr_repository"],
        "latest_image_tag": info["latest_image_tag"],
        "agent_runtime_role": info["agent_runtime_role"],
    }


def remove_runtime_resource_policy(control, agent_runtime_arn: str) -> None:
    try:
        control.delete_resource_policy(resourceArn=agent_runtime_arn)
        logger.info("Removed resource policy from MCP Runtime")
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceNotFoundException":
            raise


def sync_mcp_package_config(
    target: McpTarget,
    cfg: dict[str, Any],
    ob_docs_url: str,
) -> None:
    """Keep MCP/<pkg>/config.json aligned with app config."""
    payload = {
        "s3_bucket": cfg.get("s3_bucket") or "",
        "sharing_url": ob_docs_url,
        "ob_docs_url": ob_docs_url,
        "region": _region(cfg),
        "project_name": _project_name(cfg),
    }
    path = mcp_config_path(target)
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    logger.info("Updated %s", path)


def wait_role_propagated(seconds: int = 12) -> None:
    logger.info("Waiting %ss for IAM role propagation…", seconds)
    time.sleep(seconds)


def deploy_one_mcp(
    target: McpTarget,
    *,
    cfg: dict[str, Any],
    account_id: str,
    region: str,
    project: str,
    ob_docs_url: str,
    s3_bucket: str,
    iam,
    control,
) -> dict[str, str]:
    logger.info("=== Deploy %s ===", target.key)
    logger.info("[1/4] Sync MCP package config + IAM role")
    sync_mcp_package_config(target, cfg, ob_docs_url)
    role_arn = create_mcp_runtime_role(
        iam,
        target,
        account_id=account_id,
        region=region,
        project=project,
        s3_bucket=s3_bucket,
    )
    wait_role_propagated()

    logger.info("[2/4] Build & push Docker image from %s", mcp_dir(target))
    repository, image_tag = push_mcp_image(
        target,
        account_id=account_id,
        region=region,
        project=project,
    )

    logger.info("[3/4] Create/update AgentCore Runtime (MCP protocol)")
    mcp_info = create_or_update_mcp_runtime(
        control,
        target,
        account_id=account_id,
        region=region,
        project=project,
        role_arn=role_arn,
        repository=repository,
        image_tag=image_tag,
        ob_docs_url=ob_docs_url,
    )

    prefix = target.config_prefix
    cfg[f"{prefix}_runtime_arn"] = mcp_info["agent_runtime_arn"]
    cfg[f"{prefix}_url"] = mcp_info["mcp_url"]
    cfg[f"{prefix}_role"] = mcp_info["agent_runtime_role"]
    cfg[f"{prefix}_ecr_repository"] = mcp_info["ecr_repository"]
    cfg[f"{prefix}_image_tag"] = mcp_info["latest_image_tag"]

    logger.info("Done %s.", target.key)
    logger.info("  runtime_arn = %s", cfg[f"{prefix}_runtime_arn"])
    logger.info("  mcp_url     = %s", cfg[f"{prefix}_url"])
    return mcp_info


def _resolve_targets(raw: str) -> list[McpTarget]:
    value = (raw or "use-vault").strip().lower()
    if value in ("all", "*"):
        return [TARGETS["use-vault"], TARGETS["search-note"]]
    if value not in TARGETS:
        choices = ", ".join([*TARGETS.keys(), "all"])
        raise SystemExit(f"Unknown --target {raw!r}; choose one of: {choices}")
    return [TARGETS[value]]


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description=(
            "Deploy MCP packages as AgentCore Runtime (MCP protocol, IAM). "
            "No Gateway — other apps connect with SigV4 to the MCP URL."
        )
    )
    parser.add_argument(
        "--target",
        default="use-vault",
        help="MCP to deploy: use-vault (default), search-note, or all",
    )
    args = parser.parse_args(argv)
    targets = _resolve_targets(args.target)

    cfg = load_config()
    project = _project_name(cfg)
    region = _region(cfg)
    ob_docs_url = _sharing_url(cfg)
    s3_bucket = (cfg.get("s3_bucket") or "").strip()

    try:
        sts = boto3.client("sts", region_name=region)
        account_id = str(sts.get_caller_identity()["Account"])
    except NoCredentialsError:
        logger.error("AWS credentials are not configured")
        return 1

    if str(cfg.get("accountId") or "") != account_id:
        cfg["accountId"] = account_id
    cfg["region"] = region

    iam = boto3.client("iam")
    sm = boto3.client("secretsmanager", region_name=region)
    control = boto3.client("bedrock-agentcore-control", region_name=region)

    logger.info("Ensure vault-agent-token secret (%s)", f"{project}/vault-agent-token")
    secret_arn = ensure_vault_agent_token(sm, project)
    logger.info("  secret ARN: %s", secret_arn)

    for target in targets:
        deploy_one_mcp(
            target,
            cfg=cfg,
            account_id=account_id,
            region=region,
            project=project,
            ob_docs_url=ob_docs_url,
            s3_bucket=s3_bucket,
            iam=iam,
            control=control,
        )

    save_config(cfg)
    logger.info(
        "Other apps: use mcp.json with type=streamable_http, "
        "auth_type=aws_sigv4, auth_service=bedrock-agentcore "
        "(see README ### MCP 활용)."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as e:
        logger.error("Command failed: %s", e)
        raise SystemExit(1) from e
    except Exception as e:
        logger.error("%s", e)
        raise SystemExit(1) from e
