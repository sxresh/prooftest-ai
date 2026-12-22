"""Tests for secret-free ECS task-definition rendering."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.render_ecs_task_definition import (
    TASK_TEMPLATE,
    TaskDefinitionConfigurationError,
    render_task_definition,
)

ACCOUNT_ID = "123456789012"
REPOSITORY = "prooftest-ai"
COMMIT_SHA = "a" * 40


def _environment(**updates: str) -> dict[str, str]:
    values = {
        "AWS_ACCOUNT_ID": ACCOUNT_ID,
        "AWS_ECS_EXECUTION_ROLE_ARN": f"arn:aws:iam::{ACCOUNT_ID}:role/prooftest-ecs-execution",
        "AWS_ECR_REPOSITORY": REPOSITORY,
        "AWS_IMAGE_URI": (
            f"{ACCOUNT_ID}.dkr.ecr.ap-south-1.amazonaws.com/{REPOSITORY}:{COMMIT_SHA}"
        ),
        "AWS_CLOUDWATCH_LOG_GROUP": "/ecs/prooftest-ai",
        "AWS_ECS_TASK_DEFINITION": "prooftest-ai-api",
        "AWS_ECS_CONTAINER_NAME": "prooftest-api",
        "PROOFTEST_FRONTEND_ORIGINS": "https://prooftest.in",
        "GOOGLE_OIDC_CLIENT_ID": "test-client.apps.googleusercontent.com",
        "GOOGLE_OIDC_REDIRECT_URI": "https://prooftest.in/auth/callback",
        "PROOFTEST_CSRF_CURRENT_KEY_ID": "current",
        "PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON": "{}",
        "AWS_SECRET_DATABASE_URL_ARN": (
            f"arn:aws:secretsmanager:ap-south-1:{ACCOUNT_ID}:secret:prooftest/database-test"
        ),
        "AWS_SECRET_GOOGLE_OIDC_CLIENT_SECRET_ARN": (
            f"arn:aws:secretsmanager:ap-south-1:{ACCOUNT_ID}:secret:prooftest/google-test"
        ),
        "AWS_SECRET_PKCE_FERNET_KEYS_ARN": (
            f"arn:aws:secretsmanager:ap-south-1:{ACCOUNT_ID}:secret:prooftest/pkce-test"
        ),
        "AWS_SECRET_CSRF_KEYS_JSON_ARN": (
            f"arn:aws:secretsmanager:ap-south-1:{ACCOUNT_ID}:secret:prooftest/csrf-test"
        ),
    }
    values.update(updates)
    return values


def test_rendered_task_definition_has_production_settings_and_secret_references() -> None:
    template = json.loads(Path(TASK_TEMPLATE).read_text(encoding="utf-8"))
    rendered = render_task_definition(template, _environment())

    assert rendered["requiresCompatibilities"] == ["FARGATE"]
    assert rendered["networkMode"] == "awsvpc"
    assert rendered["cpu"] == "1024"
    assert rendered["memory"] == "2048"
    container = rendered["containerDefinitions"][0]
    assert container["user"] == "10001:10001"
    assert container["stopTimeout"] == 60
    assert container["environment"][0] == {
        "name": "PROOFTEST_ENVIRONMENT",
        "value": "production",
    }
    assert {item["name"] for item in container["secrets"]} == {
        "DATABASE_URL",
        "GOOGLE_OIDC_CLIENT_SECRET",
        "PROOFTEST_PKCE_FERNET_KEYS",
        "PROOFTEST_CSRF_KEYS_JSON",
    }
    assert all(
        item["valueFrom"].startswith("arn:aws:secretsmanager:ap-south-1:")
        for item in container["secrets"]
    )
    assert "__RENDER_REQUIRED__" not in json.dumps(rendered)


def test_migration_task_omits_google_credentials_and_application_health_check() -> None:
    template = json.loads(Path(TASK_TEMPLATE).read_text(encoding="utf-8"))
    values = _environment()
    values.pop("GOOGLE_OIDC_CLIENT_ID")
    values.pop("GOOGLE_OIDC_REDIRECT_URI")
    values.pop("AWS_SECRET_GOOGLE_OIDC_CLIENT_SECRET_ARN")
    values["AWS_IMAGE_URI"] = (
        f"{ACCOUNT_ID}.dkr.ecr.ap-south-1.amazonaws.com/{REPOSITORY}:migrate-{COMMIT_SHA}-42"
    )
    rendered = render_task_definition(template, values, migration=True)
    container = rendered["containerDefinitions"][0]

    assert {item["name"] for item in container["secrets"]} == {
        "DATABASE_URL",
        "PROOFTEST_PKCE_FERNET_KEYS",
        "PROOFTEST_CSRF_KEYS_JSON",
    }
    assert "GOOGLE_OIDC_CLIENT_ID" not in {item["name"] for item in container["environment"]}
    assert "GOOGLE_OIDC_REDIRECT_URI" not in {item["name"] for item in container["environment"]}
    assert "healthCheck" not in container


def test_renderer_accepts_unique_deployment_run_tag() -> None:
    template = json.loads(Path(TASK_TEMPLATE).read_text(encoding="utf-8"))
    values = _environment()
    values["AWS_IMAGE_URI"] = (
        f"{ACCOUNT_ID}.dkr.ecr.ap-south-1.amazonaws.com/{REPOSITORY}:deploy-{COMMIT_SHA}-42"
    )

    rendered = render_task_definition(template, values)

    assert rendered["containerDefinitions"][0]["image"] == values["AWS_IMAGE_URI"]


@pytest.mark.parametrize(
    "updates",
    [
        {"PROOFTEST_FRONTEND_ORIGINS": "http://prooftest.in"},
        {"PROOFTEST_FRONTEND_ORIGINS": "https://prooftest.in/"},
        {"GOOGLE_OIDC_REDIRECT_URI": "http://prooftest.in/auth/callback"},
        {"GOOGLE_OIDC_REDIRECT_URI": "https://prooftest.in/other"},
        {"PROOFTEST_CSRF_CURRENT_KEY_ID": "invalid key"},
        {"AWS_ACCOUNT_ID": "not-an-account"},
        {"AWS_ECS_EXECUTION_ROLE_ARN": "arn:aws:iam::999999999999:role/wrong-account"},
        {"AWS_SECRET_DATABASE_URL_ARN": "arn:aws:secretsmanager:us-east-1:123456789012:secret:db"},
        {"AWS_IMAGE_URI": "123456789012.dkr.ecr.ap-south-1.amazonaws.com/prooftest-ai:latest"},
    ],
)
def test_renderer_rejects_invalid_production_settings(updates: dict[str, str]) -> None:
    template = json.loads(Path(TASK_TEMPLATE).read_text(encoding="utf-8"))
    with pytest.raises(TaskDefinitionConfigurationError):
        render_task_definition(template, _environment(**updates))


def test_renderer_rejects_missing_secret_reference_without_echoing_value() -> None:
    template = json.loads(Path(TASK_TEMPLATE).read_text(encoding="utf-8"))
    values = _environment(AWS_SECRET_DATABASE_URL_ARN="")

    with pytest.raises(TaskDefinitionConfigurationError) as error:
        render_task_definition(template, values)

    assert "AWS_SECRET_DATABASE_URL_ARN" in str(error.value)
    assert "prooftest/database-test" not in str(error.value)


def test_production_workflows_remain_manual_and_fail_closed() -> None:
    deploy = (Path(__file__).parents[1] / ".github/workflows/deploy-ecs.yml").read_text(
        encoding="utf-8"
    )
    migrate = (Path(__file__).parents[1] / ".github/workflows/migrate-ecs.yml").read_text(
        encoding="utf-8"
    )

    for workflow in (deploy, migrate):
        assert "workflow_dispatch:" in workflow
        assert "default: false" in workflow
        assert "github.ref == 'refs/heads/main'" in workflow
        assert "environment:\n      name: production" in workflow
        assert "id-token: write" in workflow
    assert "actions: read" in deploy
    assert "actions: read" in migrate

    assert "vars.AWS_DEPLOY_ENABLED == 'true'" in deploy
    assert "vars.AWS_MIGRATION_ENABLED == 'true'" in migrate
    assert "inputs.backup_verified" in migrate
    assert "runs?head_sha=${GITHUB_SHA}" in deploy
    assert "workflows/ci.yml/runs?head_sha=${GITHUB_SHA}" in deploy
    assert "workflows/ci.yml/runs?head_sha=${GITHUB_SHA}" in migrate
    assert ":deploy-${GITHUB_SHA}-${GITHUB_RUN_ID}" in deploy
    assert 'assignPublicIp:"DISABLED"' in migrate
    assert 'python","-m","alembic' in migrate
