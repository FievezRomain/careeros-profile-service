import json
import logging
import os
from pathlib import Path
from traceback import format_exception
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, inspect, make_url, text
from sqlalchemy.exc import OperationalError

from careeros_profile.adapters.http import CORRELATION_HEADER, Settings, create_app
from careeros_profile.adapters.migrations.runner import AlembicMigrationRunner
from careeros_profile.adapters.persistence.engine import create_profile_engine
from careeros_profile.adapters.persistence.sqlalchemy import SqlAlchemyPersistenceProbe
from careeros_profile.application.ports.authentication import AccountContext
from careeros_profile.application.ports.persistence import (
    MigrationState,
    PersistenceHealth,
)
from careeros_profile.application.use_cases.operations import MigrationStateError


class StubProbe:
    def __init__(self, ready: bool) -> None:
        self._ready = ready

    def check(self) -> PersistenceHealth:
        return PersistenceHealth(available=self._ready)


class StubMigrationRunner:
    def __init__(self, latest: bool = True) -> None:
        self.calls = 0
        self._latest = latest

    def ensure_latest(self) -> MigrationState:
        self.calls += 1
        current = ("head",) if self._latest else ()
        return MigrationState(current_heads=current, expected_heads=("head",))


SETTINGS = Settings(
    app_env="test",
    log_level="info",
    database_url="sqlite+pysqlite:///:memory:",
    oidc_issuer="https://identity.example.invalid/realms/careeros",
    oidc_audience="careeros-api",
    oidc_jwks_url="https://identity.example.invalid/realms/careeros/certs",
)


def client(ready: bool = True, migrations: StubMigrationRunner | None = None) -> TestClient:
    return TestClient(create_app(SETTINGS, StubProbe(ready), migrations or StubMigrationRunner()))


def tables(database_url: str) -> set[str]:
    engine = create_engine(database_url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


@pytest.mark.parametrize(("path", "expected"), [("/health", "ok"), ("/ready", "ready")])
def test_operational_endpoints(path: str, expected: str) -> None:
    with client() as test_client:
        response = test_client.get(path)

    assert response.status_code == 200
    assert response.json() == {"status": expected, "service": "profile-service"}
    assert response.headers[CORRELATION_HEADER]


def test_readiness_reports_owned_database_failure_without_details() -> None:
    with client(False) as test_client:
        response = test_client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "service": "profile-service"}
    assert "database" not in response.text.lower()


def test_startup_injects_runner_and_rejects_incomplete_schema() -> None:
    migrations = StubMigrationRunner()
    with client(migrations=migrations):
        pass
    assert migrations.calls == 1

    with pytest.raises(MigrationStateError), client(migrations=StubMigrationRunner(False)):
        pass


def test_profile_read_redacts_persistence_failure(caplog: pytest.LogCaptureFixture) -> None:
    markers = ("synthetic-statement", "synthetic-parameter", "synthetic-driver-detail")
    failure = OperationalError(markers[0], {"value": markers[1]}, RuntimeError(markers[2]))
    reader = Mock()
    reader.list.side_effect = failure
    verifier = Mock()
    verifier.verify.return_value = AccountContext(
        account_id=UUID(int=1), tenant_id=UUID(int=2), scopes=("profile:read",)
    )
    app = create_app(
        SETTINGS, StubProbe(True), StubMigrationRunner(), verifier, profile_item_reader=reader
    )
    correlation_id = "profile-persistence-1"
    with TestClient(app) as api:
        response = api.get(
            "/v1/profile/items",
            headers={CORRELATION_HEADER: correlation_id, "Authorization": "Bearer synthetic"},
        )
        schema = api.get("/openapi.json").json()

    response_docs = schema["paths"]["/v1/profile/items"]["get"]["responses"]["503"]
    assert "application/problem+json" in response_docs["content"]
    assert (
        "correlationId"
        in response_docs["content"]["application/problem+json"]["schema"]["properties"]
    )

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["x-correlation-id"] == correlation_id
    assert response.json()["correlationId"] == correlation_id
    assert response.json()["code"] == "PERSISTENCE_UNAVAILABLE"
    assert "persistence_failure" in caplog.text
    assert correlation_id in caplog.text
    for marker in markers:
        assert marker not in response.text
        assert marker not in caplog.text


def test_startup_redacts_persistence_failure() -> None:
    migrations = Mock()
    migrations.ensure_latest.side_effect = OperationalError(
        "synthetic-statement", {"value": "synthetic-parameter"}, RuntimeError("synthetic-driver")
    )
    with (
        pytest.raises(RuntimeError, match="Persistence startup failed") as raised,
        client(migrations=migrations),
    ):
        pytest.fail("startup accepted a persistence failure")
    assert "synthetic-" not in "".join(format_exception(raised.value))


def test_persistence_probe_checks_an_isolated_database(tmp_path: Path) -> None:
    engine = create_profile_engine(f"sqlite+pysqlite:///{tmp_path / 'probe.db'}")
    try:
        assert engine.hide_parameters
        assert SqlAlchemyPersistenceProbe(engine).check().available
    finally:
        engine.dispose()


def test_engine_omits_bind_values_from_sql_logs(caplog: pytest.LogCaptureFixture) -> None:
    marker = "synthetic-private-value"
    engine = create_profile_engine("sqlite+pysqlite:///:memory:")
    try:
        with (
            caplog.at_level(logging.INFO, logger="sqlalchemy.engine"),
            engine.connect() as connection,
        ):
            assert (
                connection.execute(text("SELECT :value"), {"value": marker}).scalar_one() == marker
            )

        assert "SELECT ?" in caplog.text
        assert marker not in caplog.text
    finally:
        engine.dispose()


def test_structured_logs_redact_query_values(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="careeros.profile.http"), client() as test_client:
        test_client.get("/ready?token=do-not-log", headers={CORRELATION_HEADER: "profile-7"})

    payload = json.loads(caplog.records[-1].message)
    assert set(payload) == {"correlation_id", "event", "method", "path", "status_code"}
    assert (payload["correlation_id"], payload["path"], payload["status_code"]) == (
        "profile-7",
        "/ready",
        200,
    )
    assert "do-not-log" not in caplog.text


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"app_env": "test", "log_level": "info", "database_url": ""},
        {
            "app_env": "staging",
            "log_level": "info",
            "database_url": "sqlite+pysqlite:///:memory:",
        },
    ],
)
def test_rejects_missing_or_invalid_configuration(values: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate(values)


def test_openapi_documents_operational_and_versioned_profile_endpoints() -> None:
    with client() as test_client:
        document = test_client.get("/openapi.json").json()

    assert set(document["paths"]) == {
        "/health",
        "/ready",
        "/v1/profile/export",
        "/v1/profile/items",
        "/v1/profile/items/{itemId}",
        "/v1/profile/items/{itemId}/confirmation",
        "/v1/profile/snapshots",
        "/v1/profile/snapshots/{snapshotId}",
        "/v1/profile/search-criteria",
        "/v1/profile/search-criteria/{action}",
        "/v1/profile/search-criteria/versions/{versionId}",
    }
    export = document["paths"]["/v1/profile/export"]["get"]["responses"]
    assert export["200"]["content"]["application/json"]["schema"]
    assert export["200"]["headers"]["Cache-Control"]["schema"]["const"] == "no-store"
    for status in ("401", "403", "503"):
        assert "application/problem+json" in export[status]["content"]
    confirmation = document["paths"]["/v1/profile/items/{itemId}/confirmation"]["put"]
    create_snapshot = document["paths"]["/v1/profile/snapshots"]["post"]
    assert confirmation["responses"]["200"]["content"]["application/json"]["schema"]
    assert create_snapshot["responses"]["201"]["content"]["application/json"]["schema"]
    idempotency_header = next(
        parameter
        for parameter in create_snapshot["parameters"]
        if parameter["name"] == "Idempotency-Key"
    )
    assert idempotency_header["required"] is True


def test_profile_export_reads_committed_records_on_postgresql() -> None:
    database_url = os.environ.get("TEST_PROFILE_DATABASE_URL")
    if database_url is None:
        pytest.skip("dedicated PostgreSQL test database unavailable")
    if make_url(database_url).database != "careeros_profile_test":
        pytest.fail("the export test requires a dedicated careeros_profile_test database")

    settings = SETTINGS.model_copy(update={"database_url": SecretStr(database_url)})
    verifier = Mock()
    verifier.verify.return_value = AccountContext(
        account_id=uuid4(), tenant_id=uuid4(), scopes=("profile:read", "profile:write")
    )
    headers = {"Authorization": "Bearer synthetic", "Idempotency-Key": str(uuid4())}
    with TestClient(create_app(settings, token_verifier=verifier)) as api:
        item = api.post(
            "/v1/profile/items", json={"kind": "skill", "name": "Synthetic skill"}, headers=headers
        )
        snapshot = api.post("/v1/profile/snapshots", headers=headers)
        export = api.get("/v1/profile/export", headers=headers)

    assert item.status_code == snapshot.status_code == 201
    assert export.status_code == 200
    assert export.json() == {
        "items": [item.json()],
        "snapshots": [snapshot.json()],
        "searchCriteriaVersions": [],
    }


def test_migrations_apply_and_roll_back_all_adapter_owned_tables(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'migration.db'}"
    migrations = AlembicMigrationRunner(database_url)

    assert migrations.ensure_latest().at_latest
    owned_tables = {
        "alembic_version",
        "profiles",
        "experiences",
        "educations",
        "skills",
        "profile_snapshots",
        "snapshot_idempotency",
        "search_criteria_versions",
        "profile_outbox_events",
    }
    assert owned_tables <= tables(database_url)
    migrations.downgrade_base()
    assert not (owned_tables - {"alembic_version"}) & tables(database_url)
