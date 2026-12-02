"""Mutations and replica fsync use the same Redis connection before replying."""

import asyncio
import os
import subprocess
import uuid
from unittest.mock import AsyncMock

import pytest
from redis.asyncio import Redis
from redis.exceptions import ReadOnlyError, ResponseError

from maeyr_serverless_common.bootstrap import DurableRedis, redis_client
from maeyr_serverless_common.errors import ServiceError


class Pipeline:
    def __init__(self, result):
        self.result = result
        self.commands = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    def execute_command(self, *args, **options):
        self.commands.append((args, options))

    async def execute(self):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["SET", "EVAL", "EVALSHA", "HSET", "ZREM", b"INCR"])
async def test_mutating_command_and_all_replica_fsync_share_one_pipeline(monkeypatch, command):
    pipeline = Pipeline([b"result", True, [1, 0], [1, 2]])
    monkeypatch.setattr(Redis, "pipeline", lambda self, transaction: pipeline)
    client = DurableRedis()
    client.required_replicas = 2
    assert await client.execute_command(command, "key", "value") == b"result"
    assert pipeline.commands[0] == ((command, "key", "value"), {})
    fence, options = pipeline.commands[1]
    assert fence[:2] == ("SET", client.fsync_fence_key)
    assert len(fence[2]) == 32 and fence[3:] == ("EX", 120)
    assert options == {}
    assert pipeline.commands[2:] == [(("WAITAOF", 1, 2, 1), {}), (("WAITAOF", 1, 2, 2999), {})]
    await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("acks", [[0, 2], [1, 1], [1, 0], [1], None, [1, "2"]])
async def test_unconfirmed_mutation_is_never_acknowledged(monkeypatch, acks):
    pipeline = Pipeline([b"result", True, [1, 2], acks])
    monkeypatch.setattr(Redis, "pipeline", lambda self, transaction: pipeline)
    client = DurableRedis()
    client.required_replicas = 2
    with pytest.raises(ServiceError, match="not fsynced by every member"):
        await client.execute_command("SET", "key", "value")
    await client.aclose()


@pytest.mark.asyncio
async def test_reads_keep_native_redis_behavior(monkeypatch):
    native = AsyncMock(return_value=b"value")
    monkeypatch.setattr(Redis, "execute_command", native)
    client = DurableRedis()
    assert await client.execute_command("INFO", "memory") == b"value"
    native.assert_awaited_once_with("INFO", "memory")
    await client.aclose()


@pytest.mark.asyncio
async def test_promoted_replica_sockets_are_discarded_without_replaying_mutation(monkeypatch):
    pipeline = Pipeline(ReadOnlyError("replica"))
    monkeypatch.setattr(Redis, "pipeline", lambda self, transaction: pipeline)
    client = DurableRedis()
    disconnect = AsyncMock()
    monkeypatch.setattr(client.connection_pool, "disconnect", disconnect)
    with pytest.raises(ServiceError, match="Redis primary changed"):
        await client.execute_command("SET", "key", "value")
    disconnect.assert_awaited_once_with(inuse_connections=False)
    assert len(pipeline.commands) == 3
    await client.aclose()


@pytest.mark.asyncio
async def test_pipeline_errors_do_not_expose_private_command_arguments(monkeypatch):
    pipeline = Pipeline(ResponseError("SET private-record private-value was rejected"))
    monkeypatch.setattr(Redis, "pipeline", lambda self, transaction: pipeline)
    client = DurableRedis()
    with pytest.raises(ServiceError) as failure:
        await client.execute_command("SET", "private-record", "private-value")
    assert "private" not in str(failure.value)
    await client.aclose()


def test_client_uses_configured_replica_count_and_disables_ambiguous_auto_replay(monkeypatch):
    monkeypatch.setenv("SERVERLESS_REDIS_ACK_REPLICAS", "2")
    client = redis_client("rediss://serverless-control:password@redis.test:6379/0")
    assert isinstance(client, DurableRedis)
    assert client.required_replicas == 2
    assert client.connection_pool.connection_kwargs["retry"]._retries == 0
    monkeypatch.setenv("SERVERLESS_REDIS_ACK_REPLICAS", "9")
    with pytest.raises(ValueError, match="ACK_REPLICAS"):
        redis_client("rediss://redis.test:6379/0")


@pytest.mark.parametrize(
    "role,suffix",
    [("control", ":fsync-fence"), ("registry", ":executing-fleet-v2:fsync-fence"),
     ("artifact", ":artifact-nonce:fsync-fence")],
)
def test_fsync_fence_stays_within_the_roles_existing_acl(monkeypatch, role, suffix):
    monkeypatch.setenv("SERVERLESS_DEPLOYMENT_ID", "preview_1")
    client = redis_client("rediss://serverless-" + role + ":password@redis.test:6379/0")
    assert client.fsync_fence_key == "{maeyr-serverless:preview_1}" + suffix


@pytest.mark.skipif(
    os.environ.get("RUN_SERVERLESS_DEPENDENCIES_REDIS") != "1",
    reason="Disposable Docker integration is explicitly opt-in",
)
@pytest.mark.asyncio
async def test_real_three_member_fsync_survives_primary_loss_and_refuses_partial_ack(monkeypatch):
    image = "docker.io/library/redis:7.4.11@sha256:4fa24486b8bcca8eec45ee0eb166edc674795e53a2b53d1a9ef263eecebaac85"
    network = "maeyr-fsync-test-" + uuid.uuid4().hex
    names = [network + "-" + str(index) for index in range(3)]
    clients = []

    def docker(*arguments, check=True):
        return subprocess.run(
            ["docker", *arguments], capture_output=True, text=True, check=check, timeout=45
        )

    docker("network", "create", network)
    try:
        for index, name in enumerate(names):
            arguments = [
                "run",
                "--rm",
                "--detach",
                "--name",
                name,
                "--network",
                network,
                "--publish",
                "127.0.0.1::6379",
                "--memory",
                "128m",
                image,
                "redis-server",
                "--appendonly",
                "yes",
                "--appendfsync",
                "always",
                "--maxmemory-policy",
                "noeviction",
                "--save",
                "",
            ]
            if index:
                arguments.extend(["--replicaof", names[0], "6379"])
            docker(*arguments)
            port = docker(
                "inspect",
                "--format",
                '{{(index (index .NetworkSettings.Ports "6379/tcp") 0).HostPort}}',
                name,
            ).stdout.strip()
            clients.append(Redis.from_url("redis://127.0.0.1:" + port))
        for _ in range(80):
            try:
                if (await clients[0].info("replication"))["connected_slaves"] == 2 and all(
                    [
                        (await member.info("replication"))["master_link_status"] == "up"
                        for member in clients[1:]
                    ]
                ):
                    break
            except Exception:
                pass
            await asyncio.sleep(0.1)
        else:
            pytest.fail("Disposable Redis replicas did not converge")
        monkeypatch.setenv("SERVERLESS_REDIS_ACK_REPLICAS", "2")
        url = "redis://127.0.0.1:" + str(clients[0].connection_pool.connection_kwargs["port"])
        durable = redis_client(url)
        clients.append(durable)
        assert await durable.set("financial-record", b"acknowledged")
        assert await clients[1].get("financial-record") == b"acknowledged"
        assert await clients[2].get("financial-record") == b"acknowledged"
        docker("stop", names[2])
        with pytest.raises(ServiceError, match="not fsynced by every member"):
            await durable.set("unconfirmed-record", b"not-acknowledged")
        await durable.connection_pool.disconnect()
        with pytest.raises(ServiceError, match="not fsynced by every member"):
            await durable.set("financial-record", b"duplicate", nx=True)
        docker("stop", names[0])
        await clients[1].replicaof("NO", "ONE")
        assert await clients[1].get("financial-record") == b"acknowledged"
    finally:
        for client in clients:
            await client.aclose()
        for name in names:
            docker("rm", "--force", name, check=False)
        docker("network", "rm", network, check=False)
