"""Profile policy tests; native execution coverage lives with the owning service."""

import os
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from maeyr_platform.directory import project_user_indexes as module
from maeyr_platform.directory.project_user_indexes import (
    EXISTING_IDENTITY_INDEX,
    IDENTITY_INDEX,
    SCOPE_KEYS,
    ProjectUserIndexesUnavailable,
    ProjectUserIndexPreparationRequired,
    assess_profile_index_contract,
    collect_unique_profile_fields,
    prepare_project_user_indexes,
    profile_index_manifest,
)

SCHEMA = {"fields": [{"name": "staff", "unique": True}]}


def metadata(schemas=None):
    return {
        index.name: {"key": index.keys, **index.options()}
        for index in profile_index_manifest(schemas or [SCHEMA])
    }


def test_all_advisory_unique_columns_are_native_constraints():
    schema = {
        "primary_key": "key",
        "fields": [{"name": "declared", "unique": True}],
        "connector_bindings": [{"profile_field": "bound"}],
        "match_rules": [
            {"channel": "slack", "field": "matched"},
            {"channel": "*", "field": "lookup"},
        ],
        "agent_connectors": [{"primary_key_field": "connector"}],
    }
    assert collect_unique_profile_fields(schema) == {"key", "declared", "bound", "matched"}
    manifest = profile_index_manifest([schema])
    assert {index.name for index in manifest if index.unique} == {
        IDENTITY_INDEX,
        "unique_profile_key_v2",
        "unique_profile_declared_v2",
        "unique_profile_bound_v2",
        "unique_profile_matched_v2",
    }
    assert any(index.name == "profile_lookup_lookup_v2" for index in manifest)
    assert any(index.name == "profile_lookup_connector_v2" for index in manifest)


@pytest.mark.parametrize("field", ["", "a.b", "$field", "x" * 65, None, 7])
def test_unsafe_field_identities_are_rejected(field):
    with pytest.raises(ValueError):
        profile_index_manifest([{"fields": [{"name": field}]}])


@pytest.mark.parametrize(
    "schema",
    [
        {"fields": "not-list"},
        {"fields": [None]},
        {"fields": [{"name": "a", "unique": "false"}]},
        {"fields": [{"name": "a", "required": 1}]},
        {"fields": [{"name": "a", "type": "unknown"}]},
        {"fields": [{"name": f"f{number}", "unique": True} for number in range(9)]},
    ],
)
def test_malformed_or_excessive_schema_is_not_reinterpreted(schema):
    with pytest.raises(ValueError):
        profile_index_manifest([schema])


@pytest.mark.parametrize(
    "alteration",
    [
        {"unique": False},
        {"sparse": True},
        {"hidden": True},
        {"expireAfterSeconds": 1},
        {"buildUUID": "unfinished"},
        {"partialFilterExpression": {"profile.staff": {"$exists": True}}},
        {"collation": {"locale": "en"}},
        {"key": [("org_id", 1), ("project_id", 1), ("profile.staff", 1)]},
    ],
)
async def test_conflicting_or_uncommitted_indexes_never_pass_or_mutate(monkeypatch, alteration):
    indexes = metadata()
    indexes["unique_profile_staff_v2"].update(alteration)
    monkeypatch.setattr(module, "mongodb_index_information", AsyncMock(return_value=indexes))
    coll = SimpleNamespace(create_index=AsyncMock(), drop_index=AsyncMock(), find_one=AsyncMock())
    with pytest.raises((ProjectUserIndexPreparationRequired, ProjectUserIndexesUnavailable)):
        await prepare_project_user_indexes(
            coll, [SCHEMA], allow_populated=True, retire_obsolete=True
        )
    coll.create_index.assert_not_awaited()
    coll.drop_index.assert_not_awaited()


async def test_fifty_indexes_never_switch_uniqueness_to_advisory_only(monkeypatch):
    indexes = {f"customer_{number}": {"key": [(f"other{number}", 1)]} for number in range(50)}
    indexes["_id_"] = {"key": [("_id", 1)]}
    monkeypatch.setattr(module, "mongodb_index_information", AsyncMock(return_value=indexes))

    async def create(keys, **options):
        indexes[options["name"]] = {"key": keys, **options}

    coll = SimpleNamespace(
        create_index=AsyncMock(side_effect=create),
        drop_index=AsyncMock(),
        find_one=AsyncMock(return_value=None),
    )
    await prepare_project_user_indexes(coll, [SCHEMA])
    assert "unique_profile_staff_v2" in indexes
    assert indexes["unique_profile_staff_v2"]["unique"] is True


async def test_native_index_limit_refuses_without_any_creation(monkeypatch):
    indexes = {f"customer_{number}": {"key": [(f"other{number}", 1)]} for number in range(60)}
    monkeypatch.setattr(module, "mongodb_index_information", AsyncMock(return_value=indexes))
    coll = SimpleNamespace(
        create_index=AsyncMock(), drop_index=AsyncMock(), find_one=AsyncMock(return_value=None)
    )
    with pytest.raises(ProjectUserIndexPreparationRequired):
        await prepare_project_user_indexes(coll, [SCHEMA], allow_populated=True)
    coll.create_index.assert_not_awaited()


async def test_missing_constraint_check_only_never_bootstraps(monkeypatch):
    monkeypatch.setattr(module, "mongodb_index_information", AsyncMock(return_value={}))
    coll = SimpleNamespace(create_index=AsyncMock(), find_one=AsyncMock(return_value=None))
    with pytest.raises(ProjectUserIndexPreparationRequired):
        await prepare_project_user_indexes(coll, [SCHEMA], check_only=True)
    coll.create_index.assert_not_awaited()
    coll.find_one.assert_not_awaited()


async def test_old_field_named_v2_is_not_mistaken_for_a_current_constraint(monkeypatch):
    schema = {"fields": [{"name": "staff_v2", "unique": True}]}
    indexes = metadata([schema])
    indexes["unique_profile_staff_v2"] = {
        "key": SCOPE_KEYS + [("profile.staff_v2", 1)],
        "unique": True,
        "sparse": True,
    }
    monkeypatch.setattr(module, "mongodb_index_information", AsyncMock(return_value=indexes))
    coll = SimpleNamespace(
        create_index=AsyncMock(),
        drop_index=AsyncMock(side_effect=lambda name, **kwargs: indexes.pop(name)),
    )
    await prepare_project_user_indexes(coll, [schema], retire_obsolete=True)
    assert "unique_profile_staff_v2" not in indexes
    assert "unique_profile_staff_v2_v2" in indexes


async def test_lease_fence_refusal_prevents_every_ddl_mutation(monkeypatch):
    monkeypatch.setattr(module, "mongodb_index_information", AsyncMock(return_value={}))
    coll = SimpleNamespace(
        create_index=AsyncMock(), drop_index=AsyncMock(), find_one=AsyncMock(return_value=None)
    )
    fence = AsyncMock(side_effect=ProjectUserIndexesUnavailable())
    with pytest.raises(ProjectUserIndexesUnavailable):
        await prepare_project_user_indexes(
            coll, [SCHEMA], allow_populated=True, before_mutation=fence
        )
    coll.create_index.assert_not_awaited()
    coll.drop_index.assert_not_awaited()


def test_unknown_old_specification_is_never_a_retirement_permission():
    indexes = metadata()
    indexes["unique_profile_staff"] = {
        "key": SCOPE_KEYS + [("profile.staff", 1)],
        "unique": False,
        "sparse": True,
    }
    before = deepcopy(indexes)
    with pytest.raises(ProjectUserIndexPreparationRequired):
        assess_profile_index_contract(indexes, [SCHEMA])
    assert indexes == before


async def test_exact_existing_identity_is_ready_without_ddl(monkeypatch):
    indexes = metadata()
    indexes[EXISTING_IDENTITY_INDEX] = indexes.pop(IDENTITY_INDEX)
    monkeypatch.setattr(module, "mongodb_index_information", AsyncMock(return_value=indexes))
    collection = SimpleNamespace(create_index=AsyncMock(), drop_index=AsyncMock())
    await prepare_project_user_indexes(collection, [SCHEMA], check_only=True)
    await prepare_project_user_indexes(collection, [SCHEMA], retire_obsolete=True)
    collection.create_index.assert_not_awaited()
    collection.drop_index.assert_not_awaited()


@pytest.mark.parametrize(
    "alteration",
    [
        {"unique": False},
        {"sparse": True},
        {"hidden": True},
        {"expireAfterSeconds": 1},
        {"buildUUID": "unfinished"},
        {"partialFilterExpression": {"customer_user_id": {"$exists": True}}},
        {"collation": {"locale": "en"}},
        {"key": [("org_id", 1), ("project_id", 1), ("customer_user_id", 1)]},
    ],
)
async def test_existing_identity_drift_is_refused_without_ddl(monkeypatch, alteration):
    indexes = metadata()
    indexes[EXISTING_IDENTITY_INDEX] = indexes.pop(IDENTITY_INDEX)
    indexes[EXISTING_IDENTITY_INDEX].update(alteration)
    monkeypatch.setattr(module, "mongodb_index_information", AsyncMock(return_value=indexes))
    collection = SimpleNamespace(create_index=AsyncMock(), drop_index=AsyncMock())
    with pytest.raises((ProjectUserIndexPreparationRequired, ProjectUserIndexesUnavailable)):
        await prepare_project_user_indexes(
            collection, [SCHEMA], allow_populated=True, retire_obsolete=True
        )
    collection.create_index.assert_not_awaited()
    collection.drop_index.assert_not_awaited()


async def test_existing_identity_never_masks_conflicting_canonical_identity(monkeypatch):
    indexes = metadata()
    indexes[EXISTING_IDENTITY_INDEX] = deepcopy(indexes[IDENTITY_INDEX])
    indexes[IDENTITY_INDEX]["unique"] = False
    monkeypatch.setattr(module, "mongodb_index_information", AsyncMock(return_value=indexes))
    collection = SimpleNamespace(create_index=AsyncMock(), drop_index=AsyncMock())
    with pytest.raises(ProjectUserIndexPreparationRequired):
        await prepare_project_user_indexes(
            collection, [SCHEMA], allow_populated=True, retire_obsolete=True
        )
    collection.create_index.assert_not_awaited()
    collection.drop_index.assert_not_awaited()


def test_unrecognized_identity_name_never_supplies_contract_authority():
    indexes = metadata()
    indexes["custom_identity_name"] = indexes.pop(IDENTITY_INDEX)
    missing, _ = assess_profile_index_contract(indexes, [SCHEMA])
    assert [index.name for index in missing] == [IDENTITY_INDEX]


@pytest.fixture
async def native_project_users():
    uri = os.environ.get("PLATFORM_PROFILE_TEST_MONGO_URI")
    if not uri:
        pytest.skip("Explicit disposable loopback MongoDB replica required")
    parsed = urlsplit(uri)
    assert parsed.scheme == "mongodb" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    assert parsed.username is None and parsed.password is None and parsed.path in {"", "/"}
    assert parse_qs(parsed.query) == {
        "replicaSet": ["rs-storage-tests"],
        "directConnection": ["true"],
    }
    motor = pytest.importorskip("motor.motor_asyncio")
    client = motor.AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
    hello = await client.admin.command("hello")
    assert hello.get("setName") == "rs-storage-tests" and hello.get("isWritablePrimary")
    database = client["platform_profile_indexes_" + uuid4().hex]
    try:
        yield database["project_users"]
    finally:
        await client.drop_database(database.name)
        client.close()


async def test_native_equivalent_identity_refuses_new_name_but_preparation_reuses_it(
    native_project_users,
):
    from pymongo.errors import DuplicateKeyError, OperationFailure

    collection = native_project_users
    scope = {"account_id": "account", "org_id": "org", "project_id": "project"}
    identity = SCOPE_KEYS + [("customer_user_id", 1)]
    await collection.create_index(identity, name=EXISTING_IDENTITY_INDEX, unique=True)
    await collection.insert_one({**scope, "customer_user_id": "existing", "profile": {}})
    before = await collection.find({}).to_list(None)
    with pytest.raises(OperationFailure) as raised:
        await collection.create_index(identity, name=IDENTITY_INDEX, unique=True)
    assert raised.value.code == 85

    # The native release completes every other index without renaming the
    # complete identity constraint or changing existing customer documents.
    await prepare_project_user_indexes(
        collection, [SCHEMA], allow_populated=True, retire_obsolete=True
    )
    await prepare_project_user_indexes(collection, [SCHEMA], check_only=True)
    observed = await module.mongodb_index_information(collection)
    assert EXISTING_IDENTITY_INDEX in observed and IDENTITY_INDEX not in observed
    assert await collection.find({}).to_list(None) == before
    with pytest.raises(DuplicateKeyError):
        await collection.insert_one({**scope, "customer_user_id": "existing", "profile": {}})


async def test_native_interrupted_preparation_keeps_identity_then_retires_other_old_indexes(
    native_project_users,
):
    from pymongo.errors import DuplicateKeyError

    collection = native_project_users
    scope = {"account_id": "account", "org_id": "org", "project_id": "project"}
    await collection.create_index(
        SCOPE_KEYS + [("customer_user_id", 1)], name=EXISTING_IDENTITY_INDEX, unique=True
    )
    await collection.create_index(
        [("org_id", 1), ("project_id", 1), ("customer_user_id", 1)],
        name="project_users_unique",
        unique=True,
    )
    await collection.create_index(
        SCOPE_KEYS + [("profile.staff", 1)], name="unique_profile_staff", unique=True, sparse=True
    )
    await collection.insert_one(
        {**scope, "customer_user_id": "existing", "profile": {"staff": "value"}}
    )
    mutations = 0

    async def interrupt() -> None:
        nonlocal mutations
        mutations += 1
        if mutations == 2:
            raise ProjectUserIndexesUnavailable()

    with pytest.raises(ProjectUserIndexesUnavailable):
        await prepare_project_user_indexes(
            collection,
            [SCHEMA],
            allow_populated=True,
            retire_obsolete=True,
            before_mutation=interrupt,
        )
    observed = await module.mongodb_index_information(collection)
    assert EXISTING_IDENTITY_INDEX in observed and "project_users_unique" in observed
    assert "unique_profile_staff" in observed
    with pytest.raises(DuplicateKeyError):
        await collection.insert_one({**scope, "customer_user_id": "existing", "profile": {}})

    await prepare_project_user_indexes(
        collection, [SCHEMA], allow_populated=True, retire_obsolete=True
    )
    await prepare_project_user_indexes(collection, [SCHEMA], check_only=True)
    observed = await module.mongodb_index_information(collection)
    assert EXISTING_IDENTITY_INDEX in observed and IDENTITY_INDEX not in observed
    assert "project_users_unique" not in observed and "unique_profile_staff" not in observed
    assert "unique_profile_staff_v2" in observed


async def test_native_canonical_identity_remains_ready(native_project_users):
    collection = native_project_users
    await prepare_project_user_indexes(collection, [SCHEMA])
    await prepare_project_user_indexes(collection, [SCHEMA], check_only=True)
    observed = await module.mongodb_index_information(collection)
    assert IDENTITY_INDEX in observed and EXISTING_IDENTITY_INDEX not in observed


@pytest.mark.parametrize(
    "options",
    [
        {"unique": False},
        {"unique": True, "sparse": True},
        {"unique": True, "hidden": True},
        {"unique": True, "partialFilterExpression": {"customer_user_id": {"$exists": True}}},
        {"unique": True, "collation": {"locale": "en"}},
    ],
)
async def test_native_existing_identity_drift_is_refused_without_mutation(
    native_project_users, options
):
    collection = native_project_users
    await collection.create_index(
        SCOPE_KEYS + [("customer_user_id", 1)], name=EXISTING_IDENTITY_INDEX, **options
    )
    before = await module.mongodb_index_information(collection)
    with pytest.raises(ProjectUserIndexPreparationRequired):
        await prepare_project_user_indexes(
            collection, [SCHEMA], allow_populated=True, retire_obsolete=True
        )
    assert await module.mongodb_index_information(collection) == before


async def test_native_existing_identity_never_masks_conflicting_canonical_identity(
    native_project_users,
):
    collection = native_project_users
    keys = SCOPE_KEYS + [("customer_user_id", 1)]
    await collection.create_index(keys, name=EXISTING_IDENTITY_INDEX, unique=True)
    await collection.create_index(keys, name=IDENTITY_INDEX, unique=False)
    before = await module.mongodb_index_information(collection)
    with pytest.raises(ProjectUserIndexPreparationRequired):
        await prepare_project_user_indexes(
            collection, [SCHEMA], allow_populated=True, retire_obsolete=True
        )
    assert await module.mongodb_index_information(collection) == before
