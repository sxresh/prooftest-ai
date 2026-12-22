"""Render the secret-free ECS task definition template from deployment environment values."""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TASK_TEMPLATE = PROJECT_ROOT / "deploy" / "ecs-task-definition.json"
SECRET_VARIABLES = {
    "DATABASE_URL": "AWS_SECRET_DATABASE_URL_ARN",
    "GOOGLE_OIDC_CLIENT_SECRET": "AWS_SECRET_GOOGLE_OIDC_CLIENT_SECRET_ARN",
    "PROOFTEST_PKCE_FERNET_KEYS": "AWS_SECRET_PKCE_FERNET_KEYS_ARN",
    "PROOFTEST_CSRF_KEYS_JSON": "AWS_SECRET_CSRF_KEYS_JSON_ARN",
}
ENVIRONMENT_VARIABLES = {
    "PROOFTEST_FRONTEND_ORIGINS": "PROOFTEST_FRONTEND_ORIGINS",
    "GOOGLE_OIDC_CLIENT_ID": "GOOGLE_OIDC_CLIENT_ID",
    "GOOGLE_OIDC_REDIRECT_URI": "GOOGLE_OIDC_REDIRECT_URI",
    "PROOFTEST_CSRF_CURRENT_KEY_ID": "PROOFTEST_CSRF_CURRENT_KEY_ID",
}


class TaskDefinitionConfigurationError(ValueError):
    """Raised when non-secret ECS deployment configuration is incomplete or invalid."""


def render_task_definition(
    template: dict, environ: Mapping[str, str], *, migration: bool = False
) -> dict:
    """Return a rendered ECS definition without ever loading secret values."""
    account_id = _required(environ, "AWS_ACCOUNT_ID")
    if not re.fullmatch(r"[0-9]{12}", account_id):
        raise TaskDefinitionConfigurationError("AWS_ACCOUNT_ID must be a 12-digit account ID")

    role_arn = _required(environ, "AWS_ECS_EXECUTION_ROLE_ARN")
    if not re.fullmatch(rf"arn:aws:iam::{account_id}:role/[A-Za-z0-9+=,.@_/-]+", role_arn):
        raise TaskDefinitionConfigurationError("AWS_ECS_EXECUTION_ROLE_ARN is invalid")

    repository = _required(environ, "AWS_ECR_REPOSITORY")
    if not re.fullmatch(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*", repository):
        raise TaskDefinitionConfigurationError("AWS_ECR_REPOSITORY is invalid")
    image_uri = _required(environ, "AWS_IMAGE_URI")
    image_prefix = f"{account_id}.dkr.ecr.ap-south-1.amazonaws.com/{repository}:"
    image_tag = image_uri[len(image_prefix) :] if image_uri.startswith(image_prefix) else ""
    if not re.fullmatch(
        r"[0-9a-f]{40}|deploy-[0-9a-f]{40}-[0-9]+|migrate-[0-9a-f]{40}-[0-9]+", image_tag
    ):
        raise TaskDefinitionConfigurationError(
            "AWS_IMAGE_URI must be a tagged current-commit ECR image"
        )

    log_group = _required(environ, "AWS_CLOUDWATCH_LOG_GROUP")
    if not log_group.startswith("/ecs/") or "\n" in log_group:
        raise TaskDefinitionConfigurationError("AWS_CLOUDWATCH_LOG_GROUP is invalid")

    rendered = json.loads(json.dumps(template))
    task_family = _required(environ, "AWS_ECS_TASK_DEFINITION")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,255}", task_family):
        raise TaskDefinitionConfigurationError("AWS_ECS_TASK_DEFINITION must be an ECS family name")
    rendered["family"] = task_family
    rendered["executionRoleArn"] = role_arn
    if rendered.get("networkMode") != "awsvpc" or rendered.get("requiresCompatibilities") != [
        "FARGATE"
    ]:
        raise TaskDefinitionConfigurationError("ECS task template must target Fargate awsvpc")

    container_name = _required(environ, "AWS_ECS_CONTAINER_NAME")
    containers = [
        item
        for item in rendered.get("containerDefinitions", [])
        if item.get("name") == container_name
    ]
    if len(containers) != 1:
        raise TaskDefinitionConfigurationError(
            "AWS_ECS_CONTAINER_NAME does not match one container"
        )
    container = containers[0]
    container["image"] = image_uri
    container["logConfiguration"]["options"]["awslogs-group"] = log_group

    environment_variables = dict(ENVIRONMENT_VARIABLES)
    secret_variables = dict(SECRET_VARIABLES)
    if migration:
        environment_variables.pop("GOOGLE_OIDC_CLIENT_ID")
        environment_variables.pop("GOOGLE_OIDC_REDIRECT_URI")
        secret_variables.pop("GOOGLE_OIDC_CLIENT_SECRET")
        container["environment"] = [
            item
            for item in container["environment"]
            if item.get("name") not in {"GOOGLE_OIDC_CLIENT_ID", "GOOGLE_OIDC_REDIRECT_URI"}
        ]
        container["secrets"] = [
            item for item in container["secrets"] if item.get("name") != "GOOGLE_OIDC_CLIENT_SECRET"
        ]
        container.pop("healthCheck", None)
    for name, variable in environment_variables.items():
        value = _required(environ, variable)
        if name == "PROOFTEST_FRONTEND_ORIGINS":
            _validate_production_origins(value)
        if name == "GOOGLE_OIDC_REDIRECT_URI":
            _validate_production_redirect(value)
        if name == "PROOFTEST_CSRF_CURRENT_KEY_ID" and not re.fullmatch(
            r"[A-Za-z0-9_-]{1,32}", value
        ):
            raise TaskDefinitionConfigurationError("PROOFTEST_CSRF_CURRENT_KEY_ID is invalid")
        _replace_named(container["environment"], name, value)

    previous_keys = environ.get("PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON", "{}")
    try:
        if not isinstance(json.loads(previous_keys), dict):
            raise ValueError
    except (json.JSONDecodeError, ValueError):
        raise TaskDefinitionConfigurationError(
            "PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON must be a JSON object"
        ) from None
    _replace_named(
        container["environment"], "PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON", previous_keys
    )

    for name, variable in secret_variables.items():
        arn = _required(environ, variable)
        prefix = f"arn:aws:secretsmanager:ap-south-1:{account_id}:secret:"
        if not arn.startswith(prefix) or len(arn) <= len(prefix):
            raise TaskDefinitionConfigurationError(
                f"{variable} must reference Secrets Manager in ap-south-1"
            )
        _replace_named(container["secrets"], name, arn, field="valueFrom")

    if container.get("user") != "10001:10001" or container.get("stopTimeout", 0) < 30:
        raise TaskDefinitionConfigurationError(
            "ECS container must retain the non-root and graceful-stop settings"
        )
    if "__RENDER_REQUIRED__" in json.dumps(rendered):
        raise TaskDefinitionConfigurationError("ECS task template contains an unrendered value")
    return rendered


def _required(environ: Mapping[str, str], name: str) -> str:
    value = environ.get(name, "")
    if not isinstance(value, str) or not value.strip():
        raise TaskDefinitionConfigurationError(f"{name} is required")
    return value.strip()


def _validate_production_origins(value: str) -> None:
    origins = [origin.strip() for origin in value.split(",")]
    if not origins or any(not origin for origin in origins) or len(set(origins)) != len(origins):
        raise TaskDefinitionConfigurationError("PROOFTEST_FRONTEND_ORIGINS is invalid")
    for origin in origins:
        try:
            parsed = urlsplit(origin)
            _ = parsed.port
        except ValueError:
            raise TaskDefinitionConfigurationError(
                "PROOFTEST_FRONTEND_ORIGINS is invalid"
            ) from None
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.hostname != parsed.hostname.lower()
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
            or origin != f"https://{parsed.netloc}"
            or parsed.port == 443
        ):
            raise TaskDefinitionConfigurationError("PROOFTEST_FRONTEND_ORIGINS is invalid")


def _validate_production_redirect(value: str) -> None:
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError:
        raise TaskDefinitionConfigurationError("GOOGLE_OIDC_REDIRECT_URI is invalid") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path != "/auth/callback"
        or parsed.query
        or parsed.fragment
        or value != f"https://{parsed.netloc}{parsed.path}"
    ):
        raise TaskDefinitionConfigurationError("GOOGLE_OIDC_REDIRECT_URI is invalid")


def _replace_named(items: list[dict], name: str, value: str, *, field: str = "value") -> None:
    matches = [item for item in items if item.get("name") == name]
    if len(matches) != 1:
        raise TaskDefinitionConfigurationError(f"Task template must define {name} exactly once")
    matches[0][field] = value


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--migration", action="store_true")
    args = parser.parse_args()
    template = json.loads(TASK_TEMPLATE.read_text(encoding="utf-8"))
    rendered = render_task_definition(template, os.environ, migration=args.migration)
    args.output.write_text(json.dumps(rendered, separators=(",", ":")), encoding="utf-8")


if __name__ == "__main__":
    main()
