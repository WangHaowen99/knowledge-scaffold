from datetime import datetime, timezone

from .engine import TupleKey, object_id, subject_id, timestamp


class PDP:
    def __init__(self, store, engine, roles):
        self.store = store
        self.engine = engine
        self.roles = roles

    async def expand(self, connection, principal, cache):
        key = (principal.type, principal.id)
        if key not in cache:
            row = await connection.fetchrow("SELECT enabled,source FROM principals WHERE type=$1 AND id=$2", *key)
            result = set()
            if row and row["enabled"]:
                result.add(subject_id(*key))
                if principal.type == "user" and row["source"] == "platform":
                    external = await connection.fetch(
                        """SELECT DISTINCT p.id FROM user_links links JOIN principals p ON p.id=links.external_user
                           WHERE links.platform_user=$1 AND p.type='user' AND p.source<>'platform' AND p.enabled""",
                        principal.id,
                    )
                    result.update(subject_id("user", item["id"]) for item in external)
            cache[key] = result
        return cache[key]

    async def can_target(self, connection, resource, cache):
        key = (resource.type, resource.id)
        if key not in cache:
            if resource.type == "agent":
                cache[key] = await connection.fetchval("SELECT enabled FROM principals WHERE type=$1 AND id=$2", *key)
            else:
                cache[key] = await connection.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM resources WHERE type=$1 AND id=$2)", *key
                )
        return cache[key]

    async def evaluate(self, requests, *, batch=False):
        current_time = timestamp(datetime.now(timezone.utc))
        async with self.store.read(decision=True) as (connection, state):
            principal_cache, target_cache, offsets = {}, {}, {}
            plans = []
            for request in requests:
                kind = request.resource.type
                relation = self.roles.relation(request.action.name, kind, "check")
                if not relation or not await self.can_target(connection, request.resource, target_cache):
                    plans.append([[]])
                    continue
                principals = [await self.expand(connection, request.subject, principal_cache)]
                if request.actor:
                    principals.append(await self.expand(connection, request.actor, principal_cache))
                if not all(principals):
                    plans.append([[]])
                    continue
                target = object_id(kind, request.resource.id)
                plan = []
                for candidates in principals:
                    group = []
                    for user in sorted(candidates):
                        key = TupleKey(user, relation, target)
                        group.append(offsets.setdefault(key, len(offsets)))
                    plan.append(group)
                plans.append(plan)
            keys = list(offsets)
            if batch:
                results = await self.engine.batch_check(keys, current_time, state["model_id"])
            else:
                results = [await self.engine.check(key, current_time, state["model_id"]) for key in keys]
            return [all(any(results[index] for index in group) for group in plan) for plan in plans]

    async def search(self, request):
        current_time = timestamp(datetime.now(timezone.utc))
        async with self.store.read(decision=True) as (connection, state):
            relation = self.roles.relation(request.action.name, request.resource.type, "check")
            if relation is None:
                return []
            cache = {}
            subjects = await self.expand(connection, request.subject, cache)
            actors = await self.expand(connection, request.actor, cache) if request.actor else None
            if not subjects or actors is not None and not actors:
                return []

            async def list_for(principals):
                listed = set()
                for user in sorted(principals):
                    listed.update(
                        await self.engine.list_objects(
                            user,
                            request.resource.type,
                            relation,
                            current_time,
                            state["model_id"],
                        )
                    )
                return listed

            results = await list_for(subjects)
            if actors is not None and results:
                results &= await list_for(actors)
            if not results:
                return []
            rows = await connection.fetch(
                "SELECT id FROM resources WHERE type=$1 AND id=ANY($2::text[]) ORDER BY id",
                request.resource.type,
                sorted(results),
            )
            return [row["id"] for row in rows]
