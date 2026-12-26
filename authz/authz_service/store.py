import asyncio
import json
from contextlib import asynccontextmanager

import asyncpg

from .config import ROOT
from .engine import Edge, Engine, EngineError, TupleKey, object_id, subject_id

LOCK = 701847321


async def initialize_connection(connection):
    await connection.set_type_codec("jsonb", schema="pg_catalog", encoder=json.dumps, decoder=json.loads)


class Store:
    enterprise = False

    def __init__(self, pool, engine: Engine, roles):
        self.pool = pool
        self.engine = engine
        self.roles = roles

    @classmethod
    async def connect(cls, url, engine, roles):
        pool = await asyncpg.create_pool(url, min_size=1, max_size=8, command_timeout=20, init=initialize_connection)
        return cls(pool, engine, roles)

    async def state(self, connection):
        return await connection.fetchrow("SELECT * FROM engine_state WHERE singleton")

    async def flush(self, connection):
        state = await self.state(connection)
        if state and (state["pending_delete"] or state["pending_write"]):
            await self.engine.write(state["pending_delete"], state["pending_write"], state["model_id"])
            await connection.execute("UPDATE engine_state SET pending_delete='[]',pending_write='[]' WHERE singleton")

    @asynccontextmanager
    async def exclusive(self):
        async with self.pool.acquire(timeout=10) as connection:
            await connection.execute("SELECT pg_advisory_lock($1)", LOCK)
            try:
                yield connection
            finally:
                await connection.execute("SELECT pg_advisory_unlock($1)", LOCK)

    async def start(self, sources, callers, model, model_hash):
        async with self.exclusive() as connection:
            for migration in sorted((ROOT / "migrations").glob("*.sql")):
                await connection.execute(migration.read_text())
            if self.enterprise:
                from .manuals import initialize

                await initialize(connection)
            state = await self.state(connection)
            if state:
                if state["enterprise"] != self.enterprise:
                    raise ValueError("enterprise and personal deployments require separate authorization databases")
                self.engine.store_id = state["store_id"]
                await self.flush(connection)
            store_id, model_id = await self.engine.initialize(state, model, model_hash)
            async with connection.transaction():
                old_edges = await self.edges(connection)
                await connection.execute("INSERT INTO sources(id) VALUES('platform') ON CONFLICT DO NOTHING")
                await connection.executemany(
                    """INSERT INTO sources VALUES($1,$2,$3,$4) ON CONFLICT(id) DO UPDATE SET
                       token_env=EXCLUDED.token_env,principal_prefix=EXCLUDED.principal_prefix,
                       resource_prefix=EXCLUDED.resource_prefix""",
                    [
                        (item.id, item.token_env, item.principal_prefix, item.resource_prefix)
                        for item in sources.values()
                    ],
                )
                await connection.execute("DELETE FROM callers")
                await connection.executemany(
                    "INSERT INTO callers VALUES($1,$2,$3)",
                    [(caller.name, caller.source, sorted(caller.capabilities)) for caller in callers],
                )
                await connection.executemany(
                    """INSERT INTO roles(id,name,resource_type,permissions,source,preset) VALUES($1,$2,$3,$4,$5,TRUE)
                       ON CONFLICT(id) DO UPDATE SET name=EXCLUDED.name,resource_type=EXCLUDED.resource_type,
                       permissions=EXCLUDED.permissions,source=EXCLUDED.source,preset=TRUE""",
                    [entry for entry in self.roles.seed if entry[-1] is None or entry[-1] in sources],
                )
                await self.prune_roles(connection)
                await connection.execute(
                    """INSERT INTO engine_state(singleton,store_id,model_id,model_hash,enterprise)
                       VALUES(TRUE,$1,$2,$3,$4)
                       ON CONFLICT(singleton) DO UPDATE SET store_id=$1,model_id=$2,model_hash=$3""",
                    store_id,
                    model_id,
                    model_hash,
                    self.enterprise,
                )
                await self.stage(connection, old_edges)
            await self.flush(connection)

    async def prune_roles(self, connection, source=None):
        await connection.execute(
            """DELETE FROM roles WHERE preset AND id <> ALL($1::text[])
               AND ($2::text IS NULL OR source=$2)
               AND NOT EXISTS (SELECT FROM grants WHERE grants.role=roles.id)""",
            [entry[0] for entry in self.roles.seed],
            source,
        )

    async def edges(self, connection) -> set[Edge]:
        edges = {
            Edge(TupleKey(object_id("space", record["parent"]), "space", object_id("kb", record["id"])))
            for record in await connection.fetch("SELECT id,parent FROM resources WHERE type='kb'")
        }
        members = await connection.fetch(
            """SELECT gm.* FROM group_members gm LEFT JOIN principals p ON p.type=gm.type AND p.id=gm.member_id
               WHERE gm.type='group' OR p.enabled""",
        )
        edges.update(
            Edge(TupleKey(subject_id(row["type"], row["member_id"]), "member", object_id("group", row["group_id"])))
            for row in members
        )
        grants = await connection.fetch(
            "SELECT grants.*,roles.permissions FROM grants JOIN roles ON roles.id=grants.role"
        )
        for grant in grants:
            edges.update(self.roles.expand(grant, grant["permissions"]))
        return edges

    async def stage(self, connection, before: set[Edge], **filters):
        after = await self.edges(connection, **filters)
        deletes = [edge.key.payload() for edge in sorted(before - after, key=lambda edge: edge.key)]
        writes = [edge.payload() for edge in sorted(after - before, key=lambda edge: edge.key)]
        if deletes or writes:
            await connection.execute(
                "UPDATE engine_state SET pending_delete=$1,pending_write=$2 WHERE singleton", deletes, writes
            )

    @asynccontextmanager
    async def write(self, *, sync_edges=True, **filters):
        async with self.exclusive() as connection:
            await self.flush(connection)
            async with connection.transaction():
                if sync_edges:
                    before = await self.edges(connection, **filters)
                yield connection
                if sync_edges:
                    await self.stage(connection, before, **filters)
            await self.flush(connection)

    @asynccontextmanager
    async def mutation(self, caller, operation: str, target: str):
        async with self.write() as connection:
            yield connection
            await connection.execute(
                "INSERT INTO audit_log(caller,operation,object) VALUES($1,$2,$3)", caller, operation, target
            )

    @asynccontextmanager
    async def read(self, *, decision: bool = False):
        async with self.pool.acquire(timeout=10) as connection:
            async with connection.transaction():
                await connection.execute("SELECT pg_advisory_xact_lock_shared($1)", LOCK)
                state = await self.state(connection)
                pending = not state or state["pending_delete"] or state["pending_write"]
                if decision and pending:
                    raise EngineError("authorization changes are pending OpenFGA synchronization")
                yield connection, state

    async def recover(self):
        async with self.exclusive() as connection:
            await self.flush(connection)

    async def health(self):
        async with self.pool.acquire(timeout=5) as connection:
            await connection.fetchval("SELECT 1")
        await self.engine.health()
        async with self.read(decision=True):
            pass


DB_ERRORS = (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, asyncio.TimeoutError)
