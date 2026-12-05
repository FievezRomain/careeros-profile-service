import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from traceback import format_exception
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, inspect, make_url, text
from sqlalchemy.exc import OperationalError

from careeros_profile.adapters.http import CORRELATION_HEADER, Settings, create_app
from careeros_profile.adapters.migrations.runner import MIGRATIONS_ROOT, AlembicMigrationRunner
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
        "/v1/internal/profile/match-events",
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
    feed = document["paths"]["/v1/internal/profile/match-events"]["get"]["responses"]
    assert feed["200"]["headers"]["Cache-Control"]["schema"]["const"] == "no-store"
    assert feed["200"]["content"]["application/json"]["schema"]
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


@pytest.fixture
def postgres_profile_settings() -> Settings:
    database_url = os.environ.get("TEST_PROFILE_DATABASE_URL")
    if database_url is None:
        pytest.skip("dedicated PostgreSQL test database unavailable")
    if make_url(database_url).database != "careeros_profile_test":
        pytest.fail("the integration test requires a dedicated careeros_profile_test database")
    return SETTINGS.model_copy(update={"database_url": SecretStr(database_url)})


def test_profile_export_reads_committed_records_on_postgresql(
    postgres_profile_settings: Settings,
) -> None:
    settings = postgres_profile_settings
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


def test_match_feed_continues_after_upgrading_legacy_events(tmp_path: Path) -> None:
    database_url = f"sqlite+pysqlite:///{tmp_path / 'legacy.db'}"
    configuration = Config()
    configuration.set_main_option("script_location", str(MIGRATIONS_ROOT))
    configuration.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    command.upgrade(configuration, "20261124_0006")

    account, tenant, profile = uuid4(), uuid4(), uuid4()
    occurred_at = "2026-11-25T10:00:00+00:00"
    legacy_ids = (UUID(int=1), UUID(int=2))
    engine = create_profile_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO profiles (profile_id, tenant_id, owner_account_id) "
                    "VALUES (:profile, :tenant, :account)"
                ),
                {"profile": str(profile), "tenant": str(tenant), "account": str(account)},
            )
            for event_id in reversed(legacy_ids):
                event = {
                    "eventId": str(event_id),
                    "occurredAt": occurred_at,
                    "correlationId": "legacy-test",
                    "idempotencyKey": str(event_id),
                    "tenantId": str(tenant),
                    "accountId": str(account),
                    "changedFields": ["skills"],
                }
                connection.execute(
                    text(
                        "INSERT INTO profile_outbox_events "
                        "(event_id, profile_id, event_type, idempotency_key, correlation_id, "
                        "payload, occurred_at) VALUES (:id, :profile, "
                        "'profile.match-relevant-change.v1', :id, 'legacy-test', :payload, :at)"
                    ),
                    {
                        "id": str(event_id),
                        "profile": str(profile),
                        "payload": json.dumps(event),
                        "at": occurred_at,
                    },
                )
    finally:
        engine.dispose()

    settings = SETTINGS.model_copy(update={"database_url": SecretStr(database_url)})
    verifier = Mock()
    verifier.verify.return_value = AccountContext(
        account_id=account, tenant_id=tenant, scopes=("profile:write", "profile:match-events:read")
    )
    headers = {"Authorization": "Bearer synthetic"}
    with TestClient(create_app(settings, token_verifier=verifier)) as api:
        result = api.get("/v1/internal/profile/match-events", headers=headers)
        assert result.status_code == 200
        assert [
            (item["position"], item["event"]["eventId"]) for item in result.json()["items"]
        ] == [
            (1, str(legacy_ids[0])),
            (2, str(legacy_ids[1])),
        ]
        new_fact = api.post(
            "/v1/profile/items", json={"kind": "skill", "name": "Synthetic skill"}, headers=headers
        )
        assert new_fact.status_code == 201
        resumed = api.get("/v1/internal/profile/match-events?after=2", headers=headers)

    assert resumed.status_code == 200
    assert [item["position"] for item in resumed.json()["items"]] == [3]


def test_match_evidence_is_immutable_and_requires_a_tenant_scoped_worker(tmp_path: Path) -> None:
    settings = SETTINGS.model_copy(
        update={
            "database_url": SecretStr(f"sqlite+pysqlite:///{tmp_path / 'evidence.db'}"),
            "matching_worker_client_id": "matching-fixture",
        }
    )
    owner = AccountContext(
        account_id=uuid4(), tenant_id=uuid4(), scopes=("profile:write", "profile:match-events:read")
    )
    worker = AccountContext(
        account_id=uuid4(),
        tenant_id=owner.tenant_id,
        client_id="matching-fixture",
        scopes=("profile:match-evidence:read",),
    )
    verifier = Mock()
    verifier.verify.side_effect = {
        "owner": owner,
        "matching": worker,
        "other-tenant": worker.model_copy(update={"tenant_id": uuid4()}),
        "other-client": worker.model_copy(update={"client_id": "browser"}),
    }.__getitem__
    profile_headers = {"Authorization": "Bearer owner"}
    feed_path = "/v1/internal/profile/match-events"
    with TestClient(create_app(settings, token_verifier=verifier)) as api:
        fact = api.post(
            "/v1/profile/items",
            json={"kind": "skill", "name": "Synthetic original"},
            headers=profile_headers,
        )
        assert fact.status_code == 201
        skill_id = fact.json()["itemId"]
        feed = api.get(feed_path, headers=profile_headers).json()
        event_id = feed["items"][0]["event"]["eventId"]
        changed = api.put(
            f"/v1/profile/items/{skill_id}",
            json={"kind": "skill", "name": "Synthetic newer"},
            headers=profile_headers,
        )
        assert changed.status_code == 200
        path = f"{feed_path}/{event_id}/evidence"
        assert api.get(path).status_code == 401
        for token, status in (("owner", 403), ("other-client", 403), ("other-tenant", 404)):
            denied = api.get(path, headers={"Authorization": f"Bearer {token}"})
            assert denied.status_code == status
        result = api.get(path, headers={"Authorization": "Bearer matching"})
    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "no-store"
    assert result.json()["position"] == 1
    assert result.json()["event"]["accountId"] == str(owner.account_id)
    assert result.json()["snapshot"] == {
        "criteria": None,
        "facts": [
            {"kind": "skill", "itemId": skill_id, "name": "Synthetic original", "level": None}
        ],
    }


def test_match_feed_orders_concurrent_postgresql_changes(
    postgres_profile_settings: Settings,
) -> None:
    verifier = Mock()
    verifier.verify.return_value = AccountContext(
        account_id=uuid4(), tenant_id=uuid4(), scopes=("profile:write", "profile:match-events:read")
    )
    headers = {"Authorization": "Bearer synthetic"}
    with TestClient(create_app(postgres_profile_settings, token_verifier=verifier)) as api:

        def add_skill(name: str) -> int:
            return api.post(
                "/v1/profile/items", json={"kind": "skill", "name": name}, headers=headers
            ).status_code

        assert add_skill("Initial synthetic skill") == 201
        with ThreadPoolExecutor(max_workers=2) as workers:
            assert list(workers.map(add_skill, ("Synthetic A", "Synthetic B"))) == [201, 201]
        feed = api.get("/v1/internal/profile/match-events", headers=headers)

    assert feed.status_code == 200
    items = feed.json()["items"]
    assert [item["position"] for item in items] == [1, 2, 3]
    assert len({item["event"]["eventId"] for item in items}) == 3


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
