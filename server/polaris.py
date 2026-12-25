"""Polaris adapter. Teams and memberships persist in Polaris/PostgreSQL.

Mutations are serialized per portal process. Across both portals, database names and
team deletion are fenced by versioned writes to the team role (`fence_team`).
Reversible multi-provider changes compensate in reverse order. Deletion keeps its
catalog as a durable retry marker until last.
"""

import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from urllib.parse import quote
from uuid import uuid4

import httpx

from .models import ServiceError

MANAGED = "iceberg-portal-v2"
ROLES = {
    "reader": [
        "CATALOG_READ_PROPERTIES",
        "NAMESPACE_LIST",
        "NAMESPACE_READ_PROPERTIES",
        "TABLE_LIST",
        "TABLE_READ_PROPERTIES",
        "TABLE_READ_DATA",
        "VIEW_LIST",
        "VIEW_READ_PROPERTIES",
        "SEMANTIC_MODEL_LIST",
        "SEMANTIC_MODEL_READ",
    ],
    "writer": ["CATALOG_MANAGE_CONTENT"],
    "admin": ["CATALOG_MANAGE_CONTENT", "CATALOG_MANAGE_ACCESS", "CATALOG_MANAGE_METADATA"],
}
# One grant per shared object and nothing on the namespace or catalog: Polaris does
# not filter listings, so any list privilege would reveal every other name.
SHARE_PRIVILEGES = {"table": "TABLE_READ_DATA", "view": "VIEW_READ_PROPERTIES", "semantic-model": "SEMANTIC_MODEL_READ"}
# A listing reads only definitions: what the Bridge projects for a data catalog, never data.
LISTING_PRIVILEGES = {"table": "TABLE_READ_PROPERTIES", "view": "VIEW_READ_PROPERTIES",
                      "semantic-model": "SEMANTIC_MODEL_READ"}
LISTING_ROLE = "portal-listing-"
# The name field of a Polaris grant on one object of each kind.
GRANT_NAMES = {"table": "tableName", "view": "viewName", "semantic-model": "semanticModelName"}
MAX_SHARES = 20
# An automation principal (service account) of an extension has one principal role per
# access level: its token names exactly one, so a read token cannot write.
AUTOMATION_ROLES = {"write": ("", "writer"), "read": ("-read", "reader")}
# Shared `(team, environment)` principal roles that scope personal user tokens issued by the Bridge.
# Created lazily on first personal-token request for a team environment.
SCOPE_ROLES = {"read": ("-read", "reader"), "write": ("-write", "writer")}
SCOPE_SHARES_SUFFIX = "-shares"


def enc(value):
    return quote(value, safe="")


def catalog_role(role):
    return "admin" if role == "bucket-admin" else role


def grants(access):
    return {(id, catalog_role(d["role"])) for id, d in access.items()}


def share_grant(o):
    return {
        "type": o["kind"],
        "namespace": o["namespace"],
        GRANT_NAMES[o["kind"]]: o["name"],
        "privilege": SHARE_PRIVILEGES[o["kind"]],
    }


def listing_grant(o):
    return {**share_grant(o), "privilege": LISTING_PRIVILEGES[o["kind"]]}


def grant_key(grant):
    return json.dumps(grant, sort_keys=True)


LOG = logging.getLogger(__name__)


def buckets(access):
    return sorted(d["bucket"] for d in access.values() if d["role"] == "bucket-admin")


@contextmanager
def provision():
    undo = []
    try:
        yield undo
    except Exception:
        failed = False
        for cleanup in reversed(undo):
            try:
                cleanup()
            except Exception:
                failed = True
        if failed:
            raise ServiceError(
                502,
                "The action partially failed and cleanup was incomplete. "
                "Ask the administrator to check Polaris and RustFS.",
            ) from None
        raise


class PolarisProvider:
    def __init__(self, env, storage):
        self.url = env.get("POLARIS_URL", "http://localhost:8181")
        self.public_url = env.get("POLARIS_PUBLIC_URL", "http://localhost:8181")
        self.env = env
        self.storage = storage
        self.http = httpx.Client(timeout=15)
        self.token = None
        self.token_until = 0
        self.revoking = threading.RLock()  # A share's revocation can finish an automation principal's.

    def close(self):
        self.http.close()
        self.storage.close()

    def access_token(self):
        token = self.token  # A parallel request may clear it after a 401.
        if token and self.token_until > time.monotonic():
            return token
        response = self.http.post(
            f"{self.url}/api/catalog/v1/oauth/tokens",
            data={
                "grant_type": "client_credentials",
                "client_id": self.env.get("POLARIS_CLIENT_ID", ""),
                "client_secret": self.env.get("POLARIS_CLIENT_SECRET", ""),
                "scope": "PRINCIPAL_ROLE:ALL",
            },
            headers={"Polaris-Realm": "POLARIS"},
        )
        if response.is_error:
            raise ServiceError(
                502, "Authentication with the data provider failed. Check the server configuration."
            )
        data = response.json()
        self.token = data["access_token"]
        self.token_until = time.monotonic() + max(0, data["expires_in"] - 30)
        return data["access_token"]

    def request(self, path, method="GET", body=None, retry=True):
        try:
            response = self.http.request(
                method,
                self.url + path,
                json=body,
                headers={
                    "Authorization": f"Bearer {self.access_token()}",
                    "Polaris-Realm": "POLARIS",
                    "Content-Type": "application/json",
                },
            )
        except httpx.HTTPError as exc:
            raise ServiceError(503, "The data provider is unavailable. Check the local stack.") from exc
        if response.status_code == 401 and retry:
            self.token = None
            return self.request(path, method, body, False)
        if response.status_code == 400 and (method == "DELETE" or path.endswith("/grants?cascade=false")):
            # Polaris reports an already-absent grant as 400, not 404. Treat
            # only that explicit condition as successful idempotent removal.
            try:
                if response.json().get("error", {}).get("type") == "GRANT_NOT_FOUND":
                    return None
            except (ValueError, AttributeError):
                pass
        if response.is_error:
            status = response.status_code if response.status_code in (404, 406, 409, 503) else 502
            message = {
                404: "Not found.",
                406: "This feature is not enabled.",
                409: "This name already exists or the data has changed. Refresh the page.",
                # Polaris 1.8 answers 503 with Retry-After when authentication depends on a service that is down.
                503: "The data provider is temporarily unavailable. Try again shortly.",
            }
            raise ServiceError(
                status,
                message.get(
                    status, f"The data provider could not perform this action (HTTP {response.status_code})."
                ),
            )
        return response.json() if response.content else None

    def management(self, path, method="GET", body=None):
        return self.request(f"/api/management/v1{path}", method, body)

    def remove(self, path):
        try:
            self.management(path, "DELETE")
        except ServiceError as exc:
            if exc.status != 404:
                raise

    def update_properties(self, path, properties, *, expected_version=None):
        current = self.management(path)
        if expected_version is not None and current["entityVersion"] != expected_version:
            raise ServiceError(409, "This database changed. Refresh and try again.")
        return self.management(
            path, "PUT", {"currentEntityVersion": current["entityVersion"], "properties": properties}
        )

    def sync_storage_endpoints(self):
        """Point the vended S3 endpoint of every portal database at the current S3_ENDPOINT.

        A catalog records its endpoint when it is created, so after a new public address (a
        quick share, a reverse proxy) clients would still be sent to the old one.
        """
        endpoint = self.env.get("S3_ENDPOINT", "http://localhost:9000")
        updated = []
        for catalog in self.management("/catalogs")["catalogs"]:
            storage = catalog.get("storageConfigInfo", {})
            if not self.managed(catalog) or storage.get("storageType") != "S3" or storage.get("endpoint") == endpoint:
                continue
            # Polaris clears the properties of a catalog update that leaves them out.
            self.management(
                f"/catalogs/{enc(catalog['name'])}",
                "PUT",
                {
                    "currentEntityVersion": catalog["entityVersion"],
                    "properties": catalog["properties"],
                    "storageConfigInfo": {**storage, "endpoint": endpoint},
                },
            )
            updated.append(catalog["name"])
        return updated

    def health(self):
        try:
            self.management("/catalogs")
            status = "online"
        except ServiceError:
            status = "offline"
        return {
            "provider": "Apache Polaris",
            "status": status,
            "storage": "RustFS / S3",
            "capabilities": ["teams", "databases", "users", "roles", "connections"],
        }

    def managed(self, resource):
        return resource.get("properties", {}).get("portal.managed-by") == MANAGED

    def require(self, path):
        resource = self.management(path)
        if not self.managed(resource):
            raise ServiceError(404, "Not found.")
        return resource

    def is_share(self, resource):
        return self.managed(resource) and resource["properties"].get("portal.kind") == "share"

    def is_user(self, resource):
        # An allowlist: users carry no kind. Share and automation principals are machine
        # identities, never a user, member or portal login.
        return self.managed(resource) and resource["properties"].get("portal.kind", "user") == "user"

    def is_automation(self, resource):
        return self.managed(resource) and resource["properties"].get("portal.kind") == "automation"

    def is_scope_role(self, resource):
        return self.managed(resource) and resource["properties"].get("portal.kind") == "scope"

    def require_user(self, path):
        principal = self.require(path)
        if not self.is_user(principal):
            raise ServiceError(404, "Not found.")
        return principal

    def team(self, role):
        return {
            "id": role["name"],
            "name": role["properties"]["portal.name"],
            "description": role["properties"].get("portal.description", ""),
            "createdAt": role.get("createTimestamp"),
        }

    def list_teams(self):
        return sorted(
            [
                self.team(r)
                for r in self.management("/principal-roles")["roles"]
                if self.managed(r) and r["properties"].get("portal.kind") == "team"
            ],
            key=lambda t: t["name"],
        )

    def fence_team(self, id, *, deleting=False):
        """The team's role, read before a check that other processes could invalidate.

        Both portals write catalogs under separate locks. A writer reads this role before
        checking database names or emptiness, commits its change, then publishes with
        `commit_team`. That versioned write succeeds for only one of two racing writers.
        """
        try:
            role = self.management(f"/principal-roles/{enc(id)}")
        except ServiceError as exc:
            if exc.status == 404:
                raise ServiceError(404, "A selected team no longer exists.") from None
            raise
        if not self.managed(role) or role["properties"].get("portal.kind") != "team":
            raise ServiceError(404, "A selected team no longer exists.")
        if role["properties"].get("portal.deleting") == "true" and not deleting:
            raise ServiceError(409, "This team is being deleted.")
        return role

    def commit_team(self, role, **properties):
        try:
            self.update_properties(
                f"/principal-roles/{enc(role['name'])}",
                {**role["properties"], "portal.revision": uuid4().hex, **properties},
                expected_version=role["entityVersion"],
            )
        except ServiceError as exc:
            if exc.status in (404, 409):
                raise ServiceError(409, "This team changed at the same time. Nothing was saved; try again.") from None
            raise

    def require_teams(self, ids):
        if not ids or len(ids) != len(set(ids)):
            raise ServiceError(400, "A user must belong to at least one team; teams must be unique.")
        available = {t["id"] for t in self.list_teams()}
        if not set(ids) <= available:
            raise ServiceError(404, "A selected team no longer exists.")

    def save_team(self, data, id=None):
        existing = self.list_teams()
        if id and id not in {t["id"] for t in existing}:
            raise ServiceError(404, "Team not found.")
        # An update keeps what it leaves out (TeamUpdate); a new team has both (TeamInput).
        current = next((t for t in existing if t["id"] == id), {})
        name = current.get("name") if data.name is None else data.name
        description = current.get("description", "") if data.description is None else data.description
        if any(t["name"] == name and t["id"] != id for t in existing):
            raise ServiceError(409, "This team name already exists.")
        props = {
            "portal.managed-by": MANAGED,
            "portal.kind": "team",
            "portal.name": name,
            "portal.description": description,
        }
        if id:
            result = self.update_properties(f"/principal-roles/{enc(id)}", props)
        else:
            result = self.management(
                "/principal-roles",
                "POST",
                {"principalRole": {"name": f"team-{uuid4().hex}", "properties": props}},
            )
        return self.team(result)

    def delete_team(self, id):
        role = self.fence_team(id, deleting=True)
        if any(d["team"] == id for d in self.list_databases()):
            raise ServiceError(409, "Move or delete this team's databases first.")
        users = [u for u in self.list_users() if id in u["teams"]]
        if any(len(u["teams"]) == 1 for u in users):
            raise ServiceError(409, "This is a user's last team. Assign that user to another team first.")
        with provision() as undo:
            # Fences a database created by the user portal after the check above.
            self.commit_team(role, **{"portal.deleting": "true"})
            undo.append(lambda: self.update_properties(f"/principal-roles/{enc(id)}", role["properties"]))
            for user in users:
                roles = {m["team"]: m["role"] for m in user["memberships"]}
                self.update_memberships(user["id"], {t: r for t, r in roles.items() if t != id})
                undo.append(lambda u=user, r=roles: self.update_memberships(u["id"], r))
            # The team has no databases, so its automation principals hold no grants. A
            # revocation interrupted here is resumed by `list_automation` as an orphan.
            for item in self.list_automation(team=id):
                self.delete_automation(item["id"])
            self.delete_team_scope_roles(id)
            self.remove(f"/principal-roles/{enc(id)}")
        self.storage.delete_team_state(id)

    def database(self, catalog):
        p = catalog["properties"]
        return {
            "id": catalog["name"],
            "name": p["portal.name"],
            "team": p["portal.team"],
            "description": p.get("portal.description", ""),
            "environment": p["portal.environment"],
            "bucket": p["portal.bucket"],
            "storageLocation": p["default-base-location"],
            "createdAt": catalog.get("createTimestamp"),
            "engine": "Apache Iceberg",
            "status": "deleting" if p.get("portal.deleting") == "true" else "ready",
        }

    def list_databases(self):
        return [self.database(c) for c in self.management("/catalogs")["catalogs"] if self.managed(c)]

    def explorer_databases(self):
        """All catalogs, including catalogs created outside the portal; no raw properties."""
        return sorted(
            [
                {
                    "id": c["name"],
                    "name": c.get("properties", {}).get("portal.name", c["name"]),
                    "type": c.get("type", "INTERNAL"),
                    "managed": self.managed(c),
                    "team": c.get("properties", {}).get("portal.team"),
                    "environment": c.get("properties", {}).get("portal.environment"),
                    "status": "deleting"
                    if c.get("properties", {}).get("portal.deleting") == "true"
                    else "ready",
                }
                for c in self.management("/catalogs")["catalogs"]
            ],
            key=lambda c: c["name"],
        )

    @contextmanager
    def explorer_access(self, database):
        """Temporary metadata-listing rights for the portal's service-admin identity only.

        Deleting the unique catalog role removes its grants and all assignments.
        Existing roles and team permissions are never altered.
        """
        path = f"/catalogs/{enc(database)}"
        catalog = self.management(path)
        if catalog.get("properties", {}).get("portal.deleting") == "true":
            raise ServiceError(409, "This database is being deleted.")
        role = f"portal-explorer-{uuid4().hex}"
        role_path = f"{path}/catalog-roles/{role}"
        self.management(f"{path}/catalog-roles", "POST", {"catalogRole": {"name": role}})
        try:
            # Listing rights only, including semantic model names. The platform identity can already read more
            # through catalog_admin, so the projection below, not these grants, keeps documents in the backend.
            privileges = ("CATALOG_READ_PROPERTIES", "NAMESPACE_LIST", "TABLE_LIST", "VIEW_LIST", "SEMANTIC_MODEL_LIST")
            for privilege in privileges:
                self.management(
                    f"{role_path}/grants", "PUT", {"grant": {"type": "catalog", "privilege": privilege}}
                )
            self.management(
                f"/principal-roles/service_admin/catalog-roles/{enc(database)}",
                "PUT",
                {"catalogRole": {"name": role}},
            )
            yield
        finally:
            try:
                self.remove(role_path)
            except ServiceError as exc:
                raise ServiceError(
                    502,
                    "The temporary read role could not be removed. "
                    "Ask the portal administrator to check the portal-explorer roles in Polaris.",
                ) from exc

    def explorer_contents(self, database, namespace):
        prefix = f"/api/catalog/v1/{enc(database)}"
        encoded = enc("\x1f".join(namespace))
        with self.explorer_access(database):
            children = self.pages(
                f"{prefix}/namespaces" + (f"?parent={encoded}" if namespace else ""), "namespaces"
            )
            tables, views, models = [], [], []
            if namespace:
                path = f"{prefix}/namespaces/{encoded}"
                tables = self.pages(f"{path}/tables", "identifiers")
                views = self.pages(f"{path}/views", "identifiers")
                models = self.semantic_models(prefix, encoded)
        # Only names and namespace identifiers leave the backend, never properties,
        # table metadata, view SQL, semantic model documents or vended storage credentials.
        return {
            "database": database,
            "namespace": namespace,
            "namespaces": sorted(children),
            "tables": sorted(
                [{"name": t["name"], "namespace": t["namespace"]} for t in tables], key=lambda t: t["name"]
            ),
            "views": sorted(
                [{"name": v["name"], "namespace": v["namespace"]} for v in views], key=lambda v: v["name"]
            ),
            "semanticModels": sorted(
                [{"name": m["name"], "namespace": m["namespace"]} for m in models], key=lambda m: m["name"]
            ),
        }

    @staticmethod
    def memberships(properties):
        return dict(json.loads(properties["portal.memberships"]))

    @staticmethod
    def membership_properties(properties, roles):
        return {**properties, "portal.memberships": json.dumps(roles)}

    def user(self, principal):
        p = principal["properties"]
        roles = self.memberships(p)
        return {
            "id": principal["name"],
            "name": p["portal.name"],
            "memberships": [{"team": team, "role": role} for team, role in roles.items()],
            "teams": list(roles),
            "bucketAccess": "bucket-admin" in roles.values() and bool(p.get("portal.bucket-access-key")),
            "clientId": principal.get("clientId"),
            "createdAt": principal.get("createTimestamp"),
        }

    def list_users(self):
        return [self.user(p) for p in self.management("/principals")["principals"] if self.is_user(p)]

    def access(self, user, databases):
        roles = {m["team"]: m["role"] for m in user["memberships"]}
        # Users hold their team role in every environment; an automation principal in one.
        environment = user.get("environment")
        return {
            d["id"]: {**d, "role": roles[d["team"]]}
            for d in databases
            if d["team"] in roles and d["status"] == "ready" and environment in (None, d["environment"])
        }

    def owned_buckets(self, access):
        """The buckets for a bucket-admin's storage policy, each bound to its database by its tags.

        `portal.bucket` is a catalog property that catalog roles can edit, so a name alone could point the
        policy at another team's bucket or at every bucket. A bucket that fails is left out, not fatal.
        """
        owned = []
        for database, d in access.items():
            if d["role"] != "bucket-admin":
                continue
            if self.storage.owns_bucket(d["bucket"], database):
                owned.append(d["bucket"])
            else:
                LOG.warning("Left database %s's bucket out of a storage policy: its tags do not bind it", database)
        return sorted(owned)

    def access_holders(self):
        """Every principal role that holds team access: users, active automation principals, and scope roles."""
        return self.list_users() + [
            holder for item in self.list_automation() if item["status"] == "active"
            for holder in self.automation_holders(item)
        ] + self.scope_holders()

    def sync_access(self, user, before, after, undo, *, s3=True):
        base = f"/principal-roles/{enc(user['id'])}/catalog-roles"
        # Revoke first, then grant. No temporary union of old and new access,
        # also when a database stays in scope and only its role changes.
        for db, role in sorted(grants(before) - grants(after)):
            path = f"{base}/{enc(db)}"
            self.remove(f"{path}/{role}")
            undo.append(lambda p=path, r=role: self.management(p, "PUT", {"catalogRole": {"name": r}}))
        if s3 and buckets(before) != buckets(after):
            principal = self.require(f"/principals/{enc(user['id'])}")
            if key := principal["properties"].get("portal.bucket-access-key"):
                self.storage.set_user_buckets(key, self.owned_buckets(after))
                undo.append(lambda: self.storage.set_user_buckets(key, self.owned_buckets(before)))
        for db, role in sorted(grants(after) - grants(before)):
            path = f"{base}/{enc(db)}"
            self.management(path, "PUT", {"catalogRole": {"name": role}})
            undo.append(lambda p=path, r=role: self.remove(f"{p}/{r}"))

    def sync_team_shares(self, user, before, after, undo, *, shares=None):
        """Use personal roles so password and Keycloak identities share the same access."""
        for share in self.list_shares() if shares is None else shares:
            team = share.get("recipientTeam")
            if not team or (team in before) == (team in after):
                continue
            base = f"/principal-roles/{enc(user['id'])}/catalog-roles/{enc(share['database'])}"
            role = share["id"]
            if team in after:
                self.management(base, "PUT", {"catalogRole": {"name": role}})
                undo.append(lambda b=base, r=role: self.remove(f"{b}/{r}"))
            else:
                self.remove(f"{base}/{role}")
                undo.append(lambda b=base, r=role: self.management(b, "PUT", {"catalogRole": {"name": r}}))

    def create_database(self, data):
        team = self.fence_team(data.team)
        if any(
            d["name"] == data.name and d["team"] == data.team and d["environment"] == data.environment
            for d in self.list_databases()
        ):
            raise ServiceError(409, "This database name already exists in this team and environment.")
        id = f"db-{uuid4().hex}"
        path = f"/catalogs/{enc(id)}"
        with provision() as undo:
            bucket = self.storage.create_bucket(id, data.team)
            undo.append(lambda: self.storage.delete_empty_bucket(bucket))
            self.management(
                "/catalogs",
                "POST",
                {
                    "catalog": {
                        "name": id,
                        "type": "INTERNAL",
                        "properties": {
                            "default-base-location": f"s3://{bucket}/",
                            "portal.bucket": bucket,
                            "portal.managed-by": MANAGED,
                            "portal.team": data.team,
                            "portal.name": data.name,
                            "portal.environment": data.environment,
                            "portal.description": data.description,
                        },
                        "storageConfigInfo": {
                            "storageType": "S3",
                            "allowedLocations": [f"s3://{bucket}/"],
                            "endpoint": self.env.get("S3_ENDPOINT", "http://localhost:9000"),
                            "endpointInternal": self.env.get("S3_INTERNAL_ENDPOINT", "http://rustfs:9000"),
                            "pathStyleAccess": True,
                            "region": self.env.get("AWS_REGION", "us-east-1"),
                        },
                    }
                },
            )
            undo.append(lambda: self.remove(path))
            # The catalog is visible now: a racing create, rename or team deletion that
            # checked before it existed also read the team first, so one commit fails.
            self.commit_team(team)
            for role, privileges in ROLES.items():
                role_path = f"{path}/catalog-roles/{role}"
                self.management(f"{path}/catalog-roles", "POST", {"catalogRole": {"name": role}})
                undo.append(lambda p=role_path: self.remove(p))
                for privilege in privileges:
                    self.management(
                        f"{role_path}/grants", "PUT", {"grant": {"type": "catalog", "privilege": privilege}}
                    )
            databases = self.list_databases()
            for user in self.access_holders():
                after = self.access(user, databases)
                before = {k: v for k, v in after.items() if k != id}
                if before != after:
                    self.sync_access(user, before, after, undo)
            return self.database(self.management(path))

    def move_database(self, id, team):
        destination = self.fence_team(team)
        path = f"/catalogs/{enc(id)}"
        catalog = self.require(path)
        old = catalog["properties"]["portal.team"]
        if catalog["properties"].get("portal.deleting") == "true":
            raise ServiceError(409, "This database is being deleted. Complete the deletion first.")
        if old == team:
            return self.database(catalog)
        databases = self.list_databases()
        if any(
            d["team"] == team
            and d["name"] == catalog["properties"]["portal.name"]
            and d["environment"] == catalog["properties"]["portal.environment"]
            for d in databases
        ):
            raise ServiceError(
                409, "This database name already exists in the destination team and environment."
            )
        moved = [{**d, "team": team} if d["id"] == id else d for d in databases]
        # Publish move intent before checking shares. Creators publish their inactive
        # principal before rechecking this marker and epoch, so one side must refuse.
        # Keep the epoch even after failure to fence creators spanning an entire move.
        properties = {**catalog["properties"], "portal.share-epoch": uuid4().hex}
        properties.pop("portal.moving", None)
        with provision() as undo:
            self.update_properties(path, {**properties, "portal.moving": team}, expected_version=catalog["entityVersion"])
            undo.append(lambda: self.update_properties(path, properties))
            if self.list_shares(id):
                raise ServiceError(409, "Revoke this database's data shares first.")
            for user in self.access_holders():
                # Also re-binds when the user holds different roles in both teams.
                self.sync_access(user, self.access(user, databases), self.access(user, moved), undo)
            bucket = catalog["properties"]["portal.bucket"]
            # The tags, not the editable property, say whose bucket this is: never retag another database's.
            if not self.storage.owns_bucket(bucket, id):
                raise ServiceError(409, "The storage bucket does not belong to this database. Nothing was moved.")
            self.storage.tag_bucket(bucket, id, team)
            undo.append(lambda: self.storage.tag_bucket(bucket, id, old))
            result = self.update_properties(path, {**properties, "portal.team": team})
            # The Bridge grants automation principals in its own process. A grant that landed after the
            # revocation above is removed here; one that lands after this sees the new team and withdraws.
            self.revoke_automation_grants(old, catalog["properties"]["portal.environment"], id)
            self.revoke_scope_grants(old, catalog["properties"]["portal.environment"], id)
            # The name now counts in the destination team; the first undo restores the old team.
            self.commit_team(destination)
            return self.database(result)

    def rename_database(self, id, name, *, expected_team=None, expected_environment=None):
        path = f"/catalogs/{enc(id)}"
        catalog = self.require(path)
        if not self.managed(catalog):
            raise ServiceError(404, "Database not found.")
        properties = catalog["properties"]
        if expected_team is not None and properties["portal.team"] != expected_team:
            raise ServiceError(409, "This database changed teams. Refresh and try again.")
        if expected_environment is not None and properties["portal.environment"] != expected_environment:
            raise ServiceError(409, "This database changed environments. Refresh and try again.")
        if properties.get("portal.deleting") == "true":
            raise ServiceError(409, "This database is being deleted.")
        if properties.get("portal.moving"):
            raise ServiceError(409, "This database is being moved. Try again after the move completes.")
        if name == properties["portal.name"]:
            return self.database(catalog)
        team = self.fence_team(properties["portal.team"])
        if any(
            d["id"] != id and d["name"] == name
            and d["team"] == properties["portal.team"]
            and d["environment"] == properties["portal.environment"]
            for d in self.list_databases()
        ):
            raise ServiceError(409, "This database name already exists in this team and environment.")
        with provision() as undo:
            result = self.update_properties(
                path, {**properties, "portal.name": name}, expected_version=catalog["entityVersion"],
            )
            # Versioned, so a revert never clears a deletion marker written since.
            undo.append(lambda: self.update_properties(path, properties, expected_version=result["entityVersion"]))
            self.commit_team(team)
            return self.database(result)

    def create_user(self, data, *, identity_properties=None, activate=True):
        roles = data.roles
        self.require_teams(list(roles))
        if any(u["name"] == data.name for u in self.list_users()):
            raise ServiceError(409, "This username already exists.")
        id = f"portal-{uuid4().hex}"
        path, role_path = f"/principals/{id}", f"/principal-roles/{id}"
        key = f"portal{secrets.token_hex(12)}" if "bucket-admin" in roles.values() else None
        with provision() as undo:
            result = self.management(
                "/principals",
                "POST",
                {
                    "principal": {
                        "name": id,
                        "properties": {
                            "portal.managed-by": MANAGED,
                            "portal.name": data.name,
                            "portal.memberships": json.dumps(roles),
                            **({"portal.bucket-access-key": key} if key else {}),
                            **(identity_properties or {}),
                        },
                    }
                },
            )
            undo.append(lambda: self.remove(path))
            self.management("/principal-roles", "POST", {"principalRole": {"name": id}})
            undo.append(lambda: self.remove(role_path))
            user = self.user(result["principal"])
            access = self.access(user, self.list_databases())
            bucket_credentials = None
            if key:
                bucket_credentials = self.storage.create_user(key, self.owned_buckets(access))
                undo.append(lambda: self.storage.delete_user(key))
            # S3 policy was just created. Only grant catalog permissions here.
            self.sync_access(user, {}, access, undo, s3=False)
            self.sync_team_shares(user, set(), set(roles), undo)
            if activate:
                self.management(f"{path}/principal-roles", "PUT", {"principalRole": {"name": id}})
            return {
                "user": user,
                "credentials": result["credentials"],
                **({"bucketCredentials": bucket_credentials} if bucket_credentials else {}),
            }

    def update_memberships(self, id, roles):
        self.require_teams(list(roles))
        path = f"/principals/{enc(id)}"
        principal = self.require_user(path)
        user = self.user(principal)
        databases = self.list_databases()
        before = self.access(user, databases)
        memberships = [{"team": team, "role": role} for team, role in roles.items()]
        after = self.access({**user, "memberships": memberships}, databases)
        properties = self.membership_properties(principal["properties"], roles)
        credentials = None
        with provision() as undo:
            if "bucket-admin" in roles.values() and not properties.get("portal.bucket-access-key"):
                key = f"portal{secrets.token_hex(12)}"
                credentials = self.storage.create_user(key, self.owned_buckets(after))
                undo.append(lambda: self.storage.delete_user(key))
                properties["portal.bucket-access-key"] = key
                self.sync_access(user, before, after, undo, s3=False)
            else:
                # An existing key is retained with a deny-all policy once the last
                # bucket-admin membership goes. This preserves credentials for
                # re-promotion and lets failed changes roll back.
                self.sync_access(user, before, after, undo)
            self.sync_team_shares(user, set(user["teams"]), set(roles), undo)
            old_roles = {m["team"]: m["role"] for m in user["memberships"]}
            removed_teams = set(old_roles) - set(roles)
            downgraded_teams = {t for t, r in roles.items() if r == "reader" and old_roles.get(t, "reader") != "reader"}
            if removed_teams:
                self.revoke_user_scope_roles(id, teams=removed_teams)
            if downgraded_teams:
                self.revoke_user_scope_roles(id, teams=downgraded_teams, scopes=("write",))
            updated = self.update_properties(path, properties)
            return {
                "user": self.user(updated),
                **({"bucketCredentials": credentials} if credentials else {}),
            }

    def delete_user(self, id):
        path = f"/principals/{enc(id)}"
        principal = self.require_user(path)
        key = principal["properties"].get("portal.bucket-access-key")
        if key:
            self.storage.delete_user(key)
        # Deleting a principal role removes all associated catalog grants.
        self.revoke_user_scope_roles(id)
        self.remove(f"{path}/principal-roles/{enc(id)}")
        self.remove(f"/principal-roles/{enc(id)}")
        self.remove(path)

    def pages(self, path, key):
        values, seen, token = [], set(), None
        while True:
            query = f"pageToken={enc(token)}" if token else ""
            result = self.request(path + ("&" if "?" in path else "?") + query)
            values.extend(result.get(key, []))
            token = result.get("next-page-token")
            if not token:
                return values
            if token in seen:
                raise ServiceError(502, "The data provider returned invalid pagination.")
            seen.add(token)

    @staticmethod
    def semantic_models_path(prefix, encoded):
        """Semantic models live under Polaris's own API, beside the Iceberg REST prefix."""
        return f"{prefix.replace('/catalog/v1/', '/catalog/polaris/v1/')}/namespaces/{encoded}/semantic-models"

    def semantic_models(self, prefix, encoded):
        """Names of a namespace's semantic models; none when Polaris lacks the extension (404) or has it off (406)."""
        try:
            return self.pages(self.semantic_models_path(prefix, encoded), "identifiers")
        except ServiceError as exc:
            if exc.status not in (404, 406):
                raise
            return []

    def clear_namespace(self, prefix, namespace):
        encoded = enc("\x1f".join(namespace))
        path = f"{prefix}/namespaces/{encoded}"
        for child in self.pages(f"{prefix}/namespaces?parent={encoded}", "namespaces"):
            self.clear_namespace(prefix, child)
        for kind in ("tables", "views"):
            for item in self.pages(f"{path}/{kind}", "identifiers"):
                self.request(f"{path}/{kind}/{enc(item['name'])}", "DELETE")
        # Polaris refuses to drop a namespace that still holds semantic models (409).
        semantic = self.semantic_models_path(prefix, encoded)
        for item in self.semantic_models(prefix, encoded):
            self.request(f"{semantic}/{enc(item['name'])}", "DELETE")
        self.request(path, "DELETE")

    def delete_database(self, id, *, expected_team=None, expected_environment=None, expected_name=None):
        path = f"/catalogs/{enc(id)}"
        catalog = self.require(path)
        if not self.managed(catalog):
            raise ServiceError(404, "Database not found.")
        if expected_team is not None and catalog["properties"]["portal.team"] != expected_team:
            raise ServiceError(409, "This database changed teams. Refresh and try again.")
        if expected_environment is not None and catalog["properties"]["portal.environment"] != expected_environment:
            raise ServiceError(409, "This database changed environments. Refresh and try again.")
        # The other portal may rename between the caller's confirmation check and this read.
        # The versioned marker write below fences a rename after it.
        if expected_name is not None and catalog["properties"]["portal.name"] != expected_name:
            raise ServiceError(409, "This database was renamed. Nothing was deleted; confirm the current name.")
        if catalog["properties"].get("portal.moving"):
            raise ServiceError(409, "This database is being moved. Try again after the move completes.")
        # Before anything is taken apart: a mismatch must leave the database whole.
        self.storage.check_bucket_owner(catalog["properties"]["portal.bucket"], id)
        # Persist intent first; on retry revoke again, even after partial failure.
        # Polaris drops views with purge, which must be enabled on this catalog.
        # This is restricted to a confirmed full database deletion.
        if (
            catalog["properties"].get("portal.deleting") != "true"
            or catalog["properties"].get("polaris.config.drop-with-purge.enabled") != "true"
        ):
            self.update_properties(
                path,
                {
                    **catalog["properties"],
                    "portal.deleting": "true",
                    "polaris.config.drop-with-purge.enabled": "true",
                },
                expected_version=catalog["entityVersion"],
            )
        # External access ends with the database, before anything else is taken apart.
        for principal in self.management("/principals")["principals"]:
            if self.is_share(principal) and principal["properties"]["portal.database"] == id:
                self.delete_share(principal["name"])
        databases = self.list_databases()
        for user in self.access_holders():
            if catalog["properties"]["portal.team"] in user["teams"]:
                # Every role: the membership role may have changed since a failed attempt.
                for role in ROLES:
                    self.remove(f"/principal-roles/{enc(user['id'])}/catalog-roles/{enc(id)}/{role}")
                if user["bucketAccess"]:
                    principal = self.require(f"/principals/{enc(user['id'])}")
                    self.storage.set_user_buckets(
                        principal["properties"]["portal.bucket-access-key"],
                        self.owned_buckets(self.access(user, databases)),
                    )
        # Grant the management identity content access for recursive Iceberg cleanup.
        self.management(
            f"{path}/catalog-roles/catalog_admin/grants",
            "PUT",
            {"grant": {"type": "catalog", "privilege": "CATALOG_MANAGE_CONTENT"}},
        )
        self.management(
            f"/principal-roles/service_admin/catalog-roles/{enc(id)}",
            "PUT",
            {"catalogRole": {"name": "catalog_admin"}},
        )
        prefix = f"/api/catalog/v1/{enc(id)}"
        for namespace in self.pages(f"{prefix}/namespaces", "namespaces"):
            self.clear_namespace(prefix, namespace)
        self.storage.delete_bucket(catalog["properties"]["portal.bucket"], id)
        for role in ROLES:
            self.remove(f"{path}/catalog-roles/{role}")
        # The user gateway is a second writer: a share created there during this deletion
        # leaves a role that would block the catalog drop. Its principal is revoked as an orphan.
        # The Bridge may be reading a listing of this database too.
        for role in self.management(f"{path}/catalog-roles")["roles"]:
            if role["name"].startswith(("share-", LISTING_ROLE)):
                self.remove(f"{path}/catalog-roles/{enc(role['name'])}")
        self.remove(f"/principal-roles/service_admin/catalog-roles/{enc(id)}/catalog_admin")
        self.remove(path)

    def connection(self, id):
        catalog = self.require(f"/catalogs/{enc(id)}")
        if catalog["properties"].get("portal.deleting") == "true":
            raise ServiceError(409, "This database is being deleted.")
        return {
            "type": "iceberg-rest",
            "uri": f"{self.public_url}/api/catalog",
            "warehouse": id,
            "oauth2ServerUri": f"{self.public_url}/api/catalog/v1/oauth/tokens",
            "scope": "PRINCIPAL_ROLE:ALL",
            "s3Endpoint": self.env.get("S3_ENDPOINT", "http://localhost:9000"),
            "bucket": catalog["properties"]["portal.bucket"],
            "storageLocation": catalog["properties"]["default-base-location"],
            "credential": "<client-id>:<client-secret>",
        }

    def share(self, principal, actual=None):
        p = principal["properties"]
        objects = json.loads(p["portal.objects"])
        result = {
            "id": principal["name"],
            "name": p["portal.name"],
            "recipient": p.get("portal.recipient", ""),
            "external": p.get("portal.external", "true") == "true",
            "recipientTeam": p.get("portal.recipient-team"),
            "listed": p.get("portal.listed") == "true",
            "contact": p.get("portal.contact", ""),
            "description": p.get("portal.description", ""),
            "database": p["portal.database"],
            "objects": objects,
            "expiresAt": p.get("portal.expires-at"),
            "createdAt": principal.get("createTimestamp"),
            "createdBy": p.get("portal.created-by-name", ""),
            "clientId": principal.get("clientId"),
            "status": "revoking" if p.get("portal.deleting") == "true" else "active",
        }
        if actual is not None:
            # Polaris keys grants by entity, not name: a renamed object stays granted
            # under its new name and a recreated one is not. Show what is really granted.
            wanted = {grant_key(share_grant(o)) for o in objects}
            granted = {grant_key(g) for g in actual}
            result["objects"] = [{**o, "granted": grant_key(share_grant(o)) in granted} for o in objects]
            result["extraGrants"] = [
                {
                    "kind": g.get("type"),
                    "namespace": g.get("namespace", []),
                    "name": next((g[key] for key in GRANT_NAMES.values() if g.get(key)), ""),
                    "privilege": g["privilege"],
                }
                for g in actual
                if grant_key(g) not in wanted
            ]
        return result

    @staticmethod
    def received_objects(share):
        """What a team-share recipient can read: granted objects, plus renamed ones Polaris still grants.

        Needs a share listed with `drift=True`. Polaris keys grants by entity, so a renamed
        object keeps its grant under its new name and shows up as an extra grant.
        """
        return [
            {"kind": o["kind"], "namespace": o["namespace"], "name": o["name"]}
            for o in share["objects"] if o.get("granted")
        ] + [
            {"kind": g["kind"], "namespace": g["namespace"], "name": g["name"]}
            for g in share.get("extraGrants", []) if g["kind"] in SHARE_PRIVILEGES and g["name"]
        ]

    def share_role(self, principal):
        database = principal["properties"]["portal.database"]
        return f"/catalogs/{enc(database)}/catalog-roles/{enc(principal['name'])}"

    def finish_revoking(self, id, delete):
        """Revoke what a read found expired or half revoked.

        Parallel reads take turns: they find the same items, and Polaris fails parallel changes to one role's grants.
        """
        with self.revoking:
            try:
                delete(id)
            except ServiceError as exc:
                if exc.status != 404:  # Another read revoked it after this one listed it.
                    raise

    def share_principals(self):
        """Live shares. Expired, orphaned and half-revoked shares are revoked first.

        Expiry is enforced here, not in a user interface. The other portal process can
        delete a database concurrently; its shares then surface here as orphans.
        """
        now = datetime.now(UTC)
        databases = {c["name"] for c in self.management("/catalogs")["catalogs"] if self.managed(c)}
        live = []
        for principal in self.management("/principals")["principals"]:
            if not self.is_share(principal):
                continue
            p = principal["properties"]
            expires = p.get("portal.expires-at")
            if (
                p.get("portal.deleting") == "true"
                or p["portal.database"] not in databases
                or (expires and datetime.fromisoformat(expires) <= now)
            ):
                self.finish_revoking(principal["name"], self.delete_share)
            else:
                live.append(principal)
        return live

    def expire_shares(self):
        self.share_principals()

    def list_shares(self, database=None, *, id=None, where=None, teams=None, drift=False):
        """Live shares, of one database or with one id when given. `drift` reads each one's grants.

        That is one request per share, so a caller that needs only some of the shares passes
        `where`: it gets each share before its grants are read, and leaves out the ones it rejects.
        `teams` is a team list the caller already read; it only names the recipients.
        """
        shares = []
        for principal in self.share_principals():
            if database and principal["properties"]["portal.database"] != database:
                continue
            if id and principal["name"] != id:
                continue
            if where and not where(self.share(principal)):
                continue
            try:
                actual = self.management(f"{self.share_role(principal)}/grants")["grants"] if drift else None
            except ServiceError as exc:
                if exc.status == 404 and principal["name"] not in {p["name"] for p in self.share_principals()}:
                    continue  # Revoked since it was listed.
                raise
            shares.append(self.share(principal, actual))
        if any(s.get("recipientTeam") for s in shares):
            names = {t["id"]: t["name"] for t in (self.list_teams() if teams is None else teams)}
            for share in shares:
                if share.get("recipientTeam"):
                    share["recipientTeamName"] = names.get(share["recipientTeam"], "Deleted team")
        return sorted(shares, key=lambda s: (s["database"], s["name"]))

    def require_share(self, id):
        principal = self.require(f"/principals/{enc(id)}")
        if not self.is_share(principal):
            raise ServiceError(404, "Not found.")
        return principal

    def editable_share(self, id):
        principal = self.require_share(id)
        if principal["properties"].get("portal.deleting") == "true":
            raise ServiceError(409, "This share is being revoked.")
        return principal

    def grant_share(self, role_path, grant):
        try:
            self.management(f"{role_path}/grants", "PUT", {"grant": grant})
        except ServiceError as exc:
            if exc.status == 404:
                raise ServiceError(
                    404, "A selected table, view or semantic model no longer exists. Refresh and try again."
                ) from exc
            raise

    def revoke_share_grant(self, role_path, grant):
        try:
            self.management(f"{role_path}/grants?cascade=false", "POST", {"grant": grant})
        except ServiceError as exc:
            # The object was dropped in the meantime; Polaris removed its grants with it.
            if exc.status != 404:
                raise

    def reconcile_share(self, role_path, objects, undo):
        desired = {grant_key(g): g for g in map(share_grant, objects)}
        actual = {grant_key(g): g for g in self.management(f"{role_path}/grants")["grants"]}
        # Revoke first, then grant, against what Polaris really holds.
        for key in sorted(actual.keys() - desired.keys()):
            self.revoke_share_grant(role_path, actual[key])
            undo.append(lambda g=actual[key]: self.grant_share(role_path, g))
        for key in sorted(desired.keys() - actual.keys()):
            self.grant_share(role_path, desired[key])
            undo.append(lambda g=desired[key]: self.revoke_share_grant(role_path, g))

    def share_connection(self, principal, credentials):
        p = principal["properties"]
        connection = self.connection(p["portal.database"])
        return {
            "type": connection["type"],
            "uri": connection["uri"],
            "warehouse": connection["warehouse"],
            "oauth2ServerUri": connection["oauth2ServerUri"],
            "scope": connection["scope"],
            "accessDelegation": "vended-credentials",
            "s3Endpoint": connection["s3Endpoint"],
            "credential": f"{credentials['clientId']}:{credentials['clientSecret']}",
            # The credential cannot list namespaces or tables; these names are the contract.
            "identifiers": [
                {
                    "kind": o["kind"], "identifier": ".".join([*o["namespace"], o["name"]]),
                    # Semantic models live beside the Iceberg REST API; the recipient loads them by address.
                    **({"url": f"{connection['uri']}/polaris/v1/{enc(connection['warehouse'])}/namespaces/"
                               f"{enc(chr(31).join(o['namespace']))}/semantic-models/{enc(o['name'])}"}
                       if o["kind"] == "semantic-model" else {}),
                }
                for o in json.loads(p["portal.objects"])
            ],
        }

    def issued(self, principal, credentials):
        # The secret leaves Polaris here only; it is never stored by the portal.
        return {
            "share": self.share(principal),
            "credentials": credentials,
            "connection": self.share_connection(principal, credentials),
        }

    def create_share(self, data, created_by, *, expected_team=None):
        catalog = self.require(f"/catalogs/{enc(data.database)}")
        if catalog["properties"].get("portal.deleting") == "true":
            raise ServiceError(409, "This database is being deleted.")
        if catalog["properties"].get("portal.moving"):
            raise ServiceError(409, "This database is being moved. Try again after the move completes.")
        if expected_team is not None and catalog["properties"]["portal.team"] != expected_team:
            raise ServiceError(409, "This database changed teams. Refresh and try again.")
        if data.recipient_team:
            self.require_teams([data.recipient_team])
            if data.recipient_team == catalog["properties"]["portal.team"]:
                raise ServiceError(422, "Choose a team other than the database owner.")
        existing = self.list_shares(data.database)
        if len(existing) >= MAX_SHARES:
            raise ServiceError(409, f"A database can have at most {MAX_SHARES} data shares.")
        if any(s["name"] == data.name for s in existing):
            raise ServiceError(409, "This share name already exists in this database.")
        id = f"share-{uuid4().hex}"
        roles = f"/catalogs/{enc(data.database)}/catalog-roles"
        marker = {"portal.managed-by": MANAGED, "portal.kind": "share"}
        objects = [o.model_dump() for o in data.objects]
        with provision() as undo:
            self.management(roles, "POST", {"catalogRole": {"name": id, "properties": marker}})
            # Removing the catalog role removes its grants.
            undo.append(lambda: self.remove(f"{roles}/{id}"))
            for o in objects:
                self.grant_share(f"{roles}/{id}", share_grant(o))
            self.management("/principal-roles", "POST", {"principalRole": {"name": id, "properties": marker}})
            undo.append(lambda: self.remove(f"/principal-roles/{id}"))
            self.management(
                f"/principal-roles/{id}/catalog-roles/{enc(data.database)}", "PUT", {"catalogRole": {"name": id}}
            )
            result = self.management(
                "/principals",
                "POST",
                {
                    "principal": {
                        "name": id,
                        "properties": {
                            **marker,
                            "portal.name": data.name,
                            "portal.recipient": data.recipient,
                            "portal.external": str(data.external).lower(),
                            **({"portal.recipient-team": data.recipient_team} if data.recipient_team else {}),
                            "portal.listed": str(data.listed).lower(),
                            "portal.contact": data.contact,
                            "portal.description": data.description,
                            "portal.database": data.database,
                            "portal.objects": json.dumps(objects),
                            **({"portal.expires-at": data.expires_at.isoformat()} if data.expires_at else {}),
                            "portal.created-by": created_by["id"],
                            "portal.created-by-name": created_by["name"],
                        },
                    }
                },
            )
            undo.append(lambda: self.remove(f"/principals/{id}"))
            # The principal is now visible to a concurrent move's share preflight,
            # but its credential still has no access. Reject stale authorization,
            # including a move away and back to the same team during creation.
            current = self.require(f"/catalogs/{enc(data.database)}")["properties"]
            if (
                current.get("portal.moving")
                or current.get("portal.deleting") == "true"
                or current["portal.team"] != catalog["properties"]["portal.team"]
                or current.get("portal.share-epoch") != catalog["properties"].get("portal.share-epoch")
            ):
                raise ServiceError(409, "This database changed during share creation. Refresh and try again.")
            # Activation last: until here the new secret opens nothing.
            if data.external:
                self.management(f"/principals/{id}/principal-roles", "PUT", {"principalRole": {"name": id}})
            if data.recipient_team:
                for user in self.list_users():
                    if data.recipient_team in user["teams"]:
                        self.sync_team_shares(
                            user, set(), set(user["teams"]), undo,
                            shares=[self.share(result["principal"])],
                        )
                # Extensions the recipient team enabled in this environment read it too.
                for item in self.list_automation(team=data.recipient_team):
                    if item["environment"] == catalog["properties"]["portal.environment"]:
                        self.grant_automation_share(item, id, data.database, undo)
                self.grant_scope_share(
                    data.recipient_team, catalog["properties"]["portal.environment"], id, data.database, undo
                )
            if not data.external:
                return {"share": self.share(result["principal"])}
            return self.issued(result["principal"], result["credentials"])

    def update_share(self, id, data):
        principal = self.editable_share(id)
        properties = dict(principal["properties"])
        changed = data.model_fields_set
        if "recipient" in changed and data.recipient is not None:
            properties["portal.recipient"] = data.recipient
        if "description" in changed and data.description is not None:
            properties["portal.description"] = data.description
        if "contact" in changed and data.contact is not None:
            properties["portal.contact"] = data.contact
        if "listed" in changed and data.listed is not None:
            properties["portal.listed"] = str(data.listed).lower()
            if (not data.listed and properties.get("portal.external", "true") != "true"
                    and not properties.get("portal.recipient-team")):
                raise ServiceError(422, "A share needs a team, external access or a listing. Revoke it instead.")
        if "expires_at" in changed:
            properties.pop("portal.expires-at", None)
            if data.expires_at:
                properties["portal.expires-at"] = data.expires_at.isoformat()
        with provision() as undo:
            # Saving the selection also re-grants objects that were dropped and recreated.
            if data.objects is not None:
                objects = [o.model_dump() for o in data.objects]
                self.reconcile_share(self.share_role(principal), objects, undo)
                properties["portal.objects"] = json.dumps(objects)
            updated = self.update_properties(f"/principals/{enc(id)}", properties)
        actual = self.management(f"{self.share_role(principal)}/grants")["grants"]
        return self.share(updated, actual)

    def rotate_share(self, id):
        principal = self.editable_share(id)
        if principal["properties"].get("portal.external", "true") != "true":
            raise ServiceError(409, "This share has no external credential.")
        # `rotate` is reserved for the principal itself; `reset` keeps the client ID
        # and invalidates the old secret at once.
        result = self.management(f"/principals/{enc(id)}/reset", "POST", {})
        return self.issued(principal, result["credentials"])

    def delete_share(self, id):
        path = f"/principals/{enc(id)}"
        principal = self.require_share(id)
        # Persist intent first. The principal is the retry marker and goes last;
        # `share_principals` resumes a half-finished revocation.
        if principal["properties"].get("portal.deleting") != "true":
            self.update_properties(path, {**principal["properties"], "portal.deleting": "true"})
        # Stop external access, then remove recipient members’ catalog grants.
        self.remove(f"{path}/principal-roles/{enc(id)}")
        if team := principal["properties"].get("portal.recipient-team"):
            for user in self.list_users():
                if team in user["teams"]:
                    self.remove(
                        f"/principal-roles/{enc(user['id'])}/catalog-roles/"
                        f"{enc(principal['properties']['portal.database'])}/{enc(id)}"
                    )
            for item in self.list_automation(team=team):
                self.remove(
                    f"/principal-roles/{enc(self.automation_read_role(item))}/catalog-roles/"
                    f"{enc(principal['properties']['portal.database'])}/{enc(id)}"
                )
            self.revoke_scope_share(team, id, principal["properties"]["portal.database"])
        self.remove(self.share_role(principal))
        self.remove(f"/principal-roles/{enc(id)}")
        self.remove(path)

    # Listings: shares published to a data catalog by a listing extension through the Bridge.
    # The share's own principal is never activated for a listing; the Bridge reads definitions.

    @contextmanager
    def listing_access(self, database, objects):
        """Temporary rights to read the definitions of listed objects, for the platform identity only.

        The unique role holds no TABLE_READ_DATA and reads send no access delegation, so Polaris
        vends no storage credentials. Deleting the role removes its grants and its assignment.
        Yields the objects that could be granted: a dropped object is left out.
        """
        path = f"/catalogs/{enc(database)}"
        role = f"{LISTING_ROLE}{uuid4().hex}"
        role_path = f"{path}/catalog-roles/{role}"
        self.management(
            f"{path}/catalog-roles", "POST", {"catalogRole": {"name": role, "properties": {"portal.managed-by": MANAGED}}}
        )
        try:
            granted = []
            for o in objects:
                try:
                    self.management(f"{role_path}/grants", "PUT", {"grant": listing_grant(o)})
                except ServiceError as exc:
                    if exc.status != 404:
                        raise
                    continue
                granted.append(o)
            self.management(
                f"/principal-roles/service_admin/catalog-roles/{enc(database)}", "PUT", {"catalogRole": {"name": role}}
            )
            yield granted
        finally:
            try:
                self.remove(role_path)
            except ServiceError as exc:
                raise ServiceError(
                    502,
                    "The temporary listing role could not be removed. "
                    "Ask the portal administrator to check the portal-listing roles in Polaris.",
                ) from exc

    def sweep_listing_roles(self):
        """Remove listing roles that a stopped process left behind; returns their names."""
        removed = []
        for catalog in self.management("/catalogs")["catalogs"]:
            if not self.managed(catalog):
                continue
            path = f"/catalogs/{enc(catalog['name'])}/catalog-roles"
            for role in self.management(path)["roles"]:
                if role["name"].startswith(LISTING_ROLE):
                    self.remove(f"{path}/{enc(role['name'])}")
                    removed.append(role["name"])
        return removed

    def listing_metadata(self, database, objects):
        """(object, loaded definition) for each listed object that still exists."""
        found = []
        with self.listing_access(database, objects) as granted:
            for o in granted:
                namespace = enc("\x1f".join(o["namespace"]))
                if o["kind"] == "semantic-model":
                    path = f"/api/catalog/polaris/v1/{enc(database)}/namespaces/{namespace}/semantic-models/{enc(o['name'])}"
                else:
                    path = f"/api/catalog/v1/{enc(database)}/namespaces/{namespace}/{o['kind']}s/{enc(o['name'])}"
                try:
                    found.append((o, self.request(path)))
                except ServiceError as exc:
                    # With semantic models turned off (406) a listed model is unavailable, as a
                    # dropped object is; the listing still carries the rest.
                    if exc.status not in (403, 404) and not (exc.status == 406 and o["kind"] == "semantic-model"):
                        raise
        return found

    # Automation principals: service accounts through which extensions such as Conversational BI
    # act for a team in one environment. Their secret never leaves the bridge.

    def automation(self, principal):
        p = principal["properties"]
        return {
            "id": principal["name"],
            "name": p.get("portal.name", ""),
            "team": p["portal.team"],
            "environment": p["portal.environment"],
            "extension": p["portal.extension"],
            "status": "revoking" if p.get("portal.deleting") == "true" else "active",
            "createdAt": principal.get("createTimestamp"),
            "createdBy": p.get("portal.created-by-name", ""),
        }

    @staticmethod
    def automation_holders(item):
        """Its principal roles, shaped like users for `access` and `sync_access`."""
        return [
            {
                "id": item["id"] + suffix,
                "memberships": [{"team": item["team"], "role": role}],
                "teams": [item["team"]],
                "environment": item["environment"],
                "bucketAccess": False,
            }
            for suffix, role in AUTOMATION_ROLES.values()
        ]

    def list_automation(self, team=None, extension=None):
        """Live automation principals. Half-revoked ones and those of deleted teams are revoked first."""
        teams = None
        items = []
        for principal in self.management("/principals")["principals"]:
            if not self.is_automation(principal):
                continue
            item = self.automation(principal)
            if teams is None:
                teams = {t["id"] for t in self.list_teams()}
            if item["status"] == "revoking" or item["team"] not in teams:
                self.finish_revoking(item["id"], self.delete_automation)
                continue
            if (team is None or item["team"] == team) and (extension is None or item["extension"] == extension):
                items.append(item)
        return sorted(items, key=lambda i: (i["team"], i["extension"], i["environment"]))

    def require_automation(self, id, *, extension=None):
        try:
            principal = self.require(f"/principals/{enc(id)}")
        except ServiceError as exc:
            if exc.status == 404:
                raise ServiceError(404, "This automation principal no longer exists.") from None
            raise
        if not self.is_automation(principal) or (extension and principal["properties"]["portal.extension"] != extension):
            raise ServiceError(404, "This automation principal no longer exists.")
        if principal["properties"].get("portal.deleting") == "true":
            raise ServiceError(404, "This automation principal is being revoked.")
        return principal

    @staticmethod
    def automation_read_role(item):
        return item["id"] + AUTOMATION_ROLES["read"][0]

    def automation_shares(self, item, *, databases=None, drift=False):
        """Team shares received by the principal's team from databases in its environment.

        They reach the read role only. A share holds read grants alone, so the principal's
        write role gains nothing from it, and the read role keeps least privilege obvious.
        """
        ready = {d["id"]: d for d in (self.list_databases() if databases is None else databases)
                 if d["status"] == "ready"}
        shares = []
        for principal in self.share_principals():
            p = principal["properties"]
            database = ready.get(p["portal.database"])
            if (
                p.get("portal.recipient-team") != item["team"] or database is None
                or database["environment"] != item["environment"] or database["team"] == item["team"]
            ):
                continue
            actual = self.management(f"{self.share_role(principal)}/grants")["grants"] if drift else None
            shares.append(self.share(principal, actual))
        return shares

    def grant_automation_share(self, item, share_id, database, undo):
        base = f"/principal-roles/{enc(self.automation_read_role(item))}/catalog-roles/{enc(database)}"
        try:
            self.management(base, "PUT", {"catalogRole": {"name": share_id}})
        except ServiceError as exc:
            if exc.status != 409:
                raise
            return
        undo.append(lambda: self.remove(f"{base}/{enc(share_id)}"))

    def revoke_automation_grants(self, team, environment, database):
        for item in self.list_automation(team=team):
            if item["environment"] == environment:
                for holder in self.automation_holders(item):
                    role = holder["memberships"][0]["role"]
                    self.remove(f"/principal-roles/{enc(holder['id'])}/catalog-roles/{enc(database)}/{role}")

    def withdraw_if_moved(self, item, database):
        """After granting `item` a database, take the grant back if the database left its team or environment.

        A database move revokes before it writes the new team, and the Bridge grants from another process:
        re-reading after the grant closes that window from this side; the move closes it from the other.
        """
        try:
            p = self.require(f"/catalogs/{enc(database)}")["properties"]
        except ServiceError as exc:
            if exc.status != 404:
                raise
            return
        if (p.get("portal.team"), p.get("portal.environment")) != (item["team"], item["environment"]) \
                or p.get("portal.moving") or p.get("portal.deleting") == "true":
            for holder in self.automation_holders(item):
                role = holder["memberships"][0]["role"]
                self.remove(f"/principal-roles/{enc(holder['id'])}/catalog-roles/{enc(database)}/{role}")

    def automation_scope(self, id, *, extension=None):
        item = self.automation(self.require_automation(id, extension=extension))
        all_databases = self.list_databases()
        databases = [
            {k: d[k] for k in ("id", "name", "team", "environment", "storageLocation", "status")}
            for d in all_databases
            if d["team"] == item["team"] and d["environment"] == item["environment"] and d["status"] == "ready"
        ]
        by_id = {d["id"]: d for d in all_databases}
        received = {}
        for share in self.automation_shares(item, databases=all_databases, drift=True):
            received.setdefault(share["database"], []).extend(self.received_objects(share))
        shared = [
            {**{k: by_id[db][k] for k in ("id", "name", "team", "environment", "status")},
             "sharedObjects": list({(o["kind"], tuple(o["namespace"]), o["name"]): o for o in objects}.values())}
            for db, objects in received.items()
        ]
        return {**item, "databases": sorted(databases, key=lambda d: d["name"]),
                "sharedDatabases": sorted(shared, key=lambda d: (d["name"], d["id"]))}

    def create_automation(self, team, environment, extension, created_by):
        """One automation principal per team, environment and extension; idempotent."""
        role = self.fence_team(team)
        for item in self.list_automation(team=team, extension=extension):
            if item["environment"] == environment:
                return item, False
        id = f"svc-{uuid4().hex}"
        marker = {"portal.managed-by": MANAGED, "portal.kind": "automation"}
        with provision() as undo:
            for suffix, _ in AUTOMATION_ROLES.values():
                name = id + suffix
                self.management("/principal-roles", "POST", {"principalRole": {"name": name, "properties": marker}})
                # Removing a principal role removes its catalog-role assignments.
                undo.append(lambda n=name: self.remove(f"/principal-roles/{enc(n)}"))
            result = self.management(
                "/principals",
                "POST",
                {
                    "principal": {
                        "name": id,
                        "properties": {
                            **marker,
                            "portal.name": f"{extension}-{environment}",
                            "portal.team": team,
                            "portal.environment": environment,
                            "portal.extension": extension,
                            "portal.created-by": created_by["id"],
                            "portal.created-by-name": created_by["name"],
                        },
                    }
                },
            )
            undo.append(lambda: self.remove(f"/principals/{enc(id)}"))
            item = self.automation(result["principal"])
            databases = self.list_databases()
            for holder in self.automation_holders(item):
                self.sync_access(holder, {}, self.access(holder, databases), undo, s3=False)
            for database in self.access(self.automation_holders(item)[0], databases):
                self.withdraw_if_moved(item, database)
            for share in self.automation_shares(item, databases=databases):
                self.grant_automation_share(item, share["id"], share["database"], undo)
            # Publish against the team fence: a racing team deletion fails one side.
            self.commit_team(role)
            # Activation last: until here the principal's credential opens nothing.
            for suffix, _ in AUTOMATION_ROLES.values():
                self.management(
                    f"/principals/{enc(id)}/principal-roles", "PUT", {"principalRole": {"name": id + suffix}}
                )
            return item, True

    def reconcile_automation(self, id):
        """Grant the databases and shares that appeared while this principal was being created. Idempotent."""
        scope = self.automation_scope(id)
        for database in scope["databases"]:
            for holder in self.automation_holders(scope):
                try:
                    self.management(
                        f"/principal-roles/{enc(holder['id'])}/catalog-roles/{enc(database['id'])}",
                        "PUT",
                        {"catalogRole": {"name": holder["memberships"][0]["role"]}},
                    )
                except ServiceError as exc:
                    if exc.status != 409:
                        raise
            self.withdraw_if_moved(scope, database["id"])
        # Also heals shares created while this principal was being created.
        for share in self.automation_shares(scope):
            self.grant_automation_share(scope, share["id"], share["database"], [])
        return scope

    def delete_automation(self, id):
        path = f"/principals/{enc(id)}"
        try:
            principal = self.require(path)
        except ServiceError as exc:
            if exc.status == 404:
                return
            raise
        if not self.is_automation(principal):
            raise ServiceError(404, "This automation principal no longer exists.")
        # Persist intent first. The principal is the retry marker and goes last.
        if principal["properties"].get("portal.deleting") != "true":
            self.update_properties(path, {**principal["properties"], "portal.deleting": "true"})
        for suffix, _ in AUTOMATION_ROLES.values():
            self.remove(f"{path}/principal-roles/{enc(id + suffix)}")
            self.remove(f"/principal-roles/{enc(id + suffix)}")
        self.remove(path)

    def principal_secret(self, name):
        """The client secret this platform sets on a user or automation principal.

        Derived from the platform's own Polaris secret, so every process and replica (Bridge, user portal)
        sets the same value: a reset by one never ends the tokens another is about to request.
        """
        key = self.env.get("POLARIS_CLIENT_SECRET", "").encode()
        return hmac.new(key, b"principal-secret\0" + name.encode(), hashlib.sha256).hexdigest()

    def scoped_token(self, principal, roles):
        """A Polaris token for `principal` (its JSON) carrying only `roles`; sets the derived secret when needed."""
        name, client_id = principal["name"], principal["clientId"]
        secret = self.principal_secret(name)
        try:
            return self.principal_token(client_id, secret, roles)
        except ServiceError as exc:
            if exc.status != 401:
                raise
        # New principal, a restore, or a changed platform secret: `reset` keeps the client ID.
        self.management(f"/principals/{enc(name)}/reset", "POST", {"clientId": client_id, "clientSecret": secret})
        return self.principal_token(client_id, secret, roles)

    def automation_token(self, id, role):
        return self.scoped_token(self.require(f"/principals/{enc(id)}"), role)

    @staticmethod
    def scope_role_name(team, environment, access):
        return f"scope-{team}-{environment}{SCOPE_ROLES[access][0]}"

    @staticmethod
    def scope_shares_role_name(team, environment):
        return f"scope-{team}-{environment}{SCOPE_SHARES_SUFFIX}"

    def list_scope_roles(self, team=None, environment=None):
        roles = []
        for role in self.management("/principal-roles")["roles"]:
            if not self.is_scope_role(role):
                continue
            p = role["properties"]
            if team is not None and p.get("portal.team") != team:
                continue
            if environment is not None and p.get("portal.environment") != environment:
                continue
            roles.append(role)
        return roles

    def scope_holders(self):
        """Existing `(team, environment)` scope roles shaped like users for `access` and `sync_access`."""
        holders = []
        for role in self.list_scope_roles():
            p = role["properties"]
            kind = p.get("portal.scope")
            if kind not in SCOPE_ROLES:
                continue
            holders.append({
                "id": role["name"],
                "memberships": [{"team": p["portal.team"], "role": SCOPE_ROLES[kind][1]}],
                "teams": [p["portal.team"]],
                "environment": p["portal.environment"],
                "bucketAccess": False,
            })
        return holders

    def _ensure_scope_role(self, name, team, environment, kind):
        try:
            self.management(
                "/principal-roles",
                "POST",
                {
                    "principalRole": {
                        "name": name,
                        "properties": {
                            "portal.managed-by": MANAGED,
                            "portal.kind": "scope",
                            "portal.team": team,
                            "portal.environment": environment,
                            "portal.scope": kind,
                        },
                    }
                },
            )
        except ServiceError as exc:
            if exc.status != 409:
                raise

    def grant_scope_share(self, team, environment, share_id, database, undo):
        shares_role = self.scope_shares_role_name(team, environment)
        if not any(r["name"] == shares_role for r in self.list_scope_roles(team=team, environment=environment)):
            return
        base = f"/principal-roles/{enc(shares_role)}/catalog-roles/{enc(database)}"
        try:
            self.management(base, "PUT", {"catalogRole": {"name": share_id}})
        except ServiceError as exc:
            if exc.status != 409:
                raise
            return
        undo.append(lambda: self.remove(f"{base}/{enc(share_id)}"))

    def revoke_scope_share(self, team, share_id, database):
        for role in self.list_scope_roles(team=team):
            if role["properties"].get("portal.scope") == "shares":
                self.remove(
                    f"/principal-roles/{enc(role['name'])}/catalog-roles/{enc(database)}/{enc(share_id)}"
                )

    def revoke_scope_grants(self, team, environment, database):
        for role in self.list_scope_roles(team=team, environment=environment):
            kind = role["properties"].get("portal.scope")
            if kind in SCOPE_ROLES:
                self.remove(
                    f"/principal-roles/{enc(role['name'])}/catalog-roles/{enc(database)}/{SCOPE_ROLES[kind][1]}"
                )

    def withdraw_scope_if_moved(self, team, environment, database):
        try:
            p = self.require(f"/catalogs/{enc(database)}")["properties"]
        except ServiceError as exc:
            if exc.status != 404:
                raise
            return
        if (p.get("portal.team"), p.get("portal.environment")) != (team, environment) \
                or p.get("portal.moving") or p.get("portal.deleting") == "true":
            self.revoke_scope_grants(team, environment, database)

    def revoke_user_scope_roles(self, user_id, *, teams=None, scopes=None):
        """Remove matching scope principal roles from `user_id` so existing scoped tokens stop immediately."""
        for role in self.list_scope_roles():
            p = role["properties"]
            if teams is not None and p.get("portal.team") not in teams:
                continue
            if scopes is not None and p.get("portal.scope") not in scopes:
                continue
            self.remove(f"/principals/{enc(user_id)}/principal-roles/{enc(role['name'])}")

    def delete_team_scope_roles(self, team):
        for role in self.list_scope_roles(team=team):
            self.remove(f"/principal-roles/{enc(role['name'])}")

    def reconcile_user_scope(self, user_id, team, environment, user_role):
        """Ensure `(team, environment)` scope roles exist, match current databases/shares, and are bound to `user_id`."""
        read_role = self.scope_role_name(team, environment, "read")
        write_role = self.scope_role_name(team, environment, "write")
        shares_role = self.scope_shares_role_name(team, environment)
        self._ensure_scope_role(read_role, team, environment, "read")
        self._ensure_scope_role(write_role, team, environment, "write")
        self._ensure_scope_role(shares_role, team, environment, "shares")

        databases = self.list_databases()
        for database in databases:
            if database["team"] != team or database["environment"] != environment or database["status"] != "ready":
                continue
            for role_name, catalog_role_name in ((read_role, "reader"), (write_role, "writer")):
                try:
                    self.management(
                        f"/principal-roles/{enc(role_name)}/catalog-roles/{enc(database['id'])}",
                        "PUT",
                        {"catalogRole": {"name": catalog_role_name}},
                    )
                except ServiceError as exc:
                    if exc.status != 409:
                        raise
            self.withdraw_scope_if_moved(team, environment, database["id"])

        for share in self.automation_shares({"team": team, "environment": environment}, databases=databases):
            try:
                self.management(
                    f"/principal-roles/{enc(shares_role)}/catalog-roles/{enc(share['database'])}",
                    "PUT",
                    {"catalogRole": {"name": share["id"]}},
                )
            except ServiceError as exc:
                if exc.status != 409:
                    raise

        for role_name in (read_role, shares_role):
            try:
                self.management(
                    f"/principals/{enc(user_id)}/principal-roles",
                    "PUT",
                    {"principalRole": {"name": role_name}},
                )
            except ServiceError as exc:
                if exc.status != 409:
                    raise
        if user_role == "reader":
            self.remove(f"/principals/{enc(user_id)}/principal-roles/{enc(write_role)}")
        else:
            try:
                self.management(
                    f"/principals/{enc(user_id)}/principal-roles",
                    "PUT",
                    {"principalRole": {"name": write_role}},
                )
            except ServiceError as exc:
                if exc.status != 409:
                    raise
        return read_role, write_role, shares_role

    def linked_user(self, claims):
        """The platform user a Keycloak token belongs to: the one account-link rule of portals, Bridge and MCP.

        The token's `polaris` claim names a portal principal (principal_id 0 means: look it up by name), and that
        principal is linked to exactly this subject and issuer, and is not being set up or revoked. Otherwise 403.
        """
        mapping = claims.get("polaris") or {}
        name = mapping.get("principal_name")
        if not isinstance(name, str) or not name.startswith("portal-"):
            raise ServiceError(403, "This account has no user in the platform yet. Ask a platform administrator to add it.")
        if mapping.get("principal_id") != 0:
            raise ServiceError(403, "This account is linked to the platform incorrectly. "
                                    "Ask a platform administrator to link it again.")
        try:
            principal = self.require_user(f"/principals/{enc(name)}")
        except ServiceError as exc:
            if exc.status == 404:
                raise ServiceError(403, "This account's platform user no longer exists.") from None
            raise
        p = principal["properties"]
        if (p.get("portal.oidc-subject") != claims.get("sub") or p.get("portal.oidc-issuer") != claims.get("iss")
                or p.get("portal.identity-status", "linked") != "linked"):
            raise ServiceError(403, "This account is no longer linked to its platform user. "
                                    "Ask a platform administrator to link it again.")
        return principal

    def issue_user_token(self, user_id, team, environment, role, access):
        """A personal Polaris token for `user_id`, scoped to one team and environment (Bridge and SQL workbench).

        `role` is the caller's team role as just checked. The scope roles are bound, then the membership is
        read again: an administrator removing or downgrading the user meanwhile unbinds them, and a binding
        made after that would otherwise outlive it.
        """
        if access == "write" and role == "reader":
            raise ServiceError(403, "Your role in this team is read-only.")
        principal = self.require_user(f"/principals/{enc(user_id)}")
        p = principal["properties"]
        if not p.get("portal.oidc-subject") or p.get("portal.identity-status", "linked") != "linked":
            raise ServiceError(403, "Personal catalog tokens require a linked Keycloak identity.")
        read_role, write_role, shares_role = self.reconcile_user_scope(user_id, team, environment, role)
        principal = self.require_user(f"/principals/{enc(user_id)}")
        if self.memberships(principal["properties"]).get(team) != role:
            self.revoke_user_scope_roles(user_id, teams={team})
            raise ServiceError(409, "Your membership of this team changed. Try again.")
        return self.scoped_token(principal, (write_role if access == "write" else read_role, shares_role))

    def principal_token(self, client_id, secret, role):
        """A Polaris token carrying one or more explicit principal roles."""
        roles = (role,) if isinstance(role, str) else tuple(role)
        scope = " ".join(f"PRINCIPAL_ROLE:{r}" for r in roles)
        try:
            response = self.http.post(
                f"{self.url}/api/catalog/v1/oauth/tokens",
                data={
                    "grant_type": "client_credentials",
                    "client_id": client_id,
                    "client_secret": secret,
                    "scope": scope,
                },
                headers={"Polaris-Realm": "POLARIS"},
            )
        except httpx.HTTPError as exc:
            raise ServiceError(503, "The data provider is unavailable.") from exc
        if response.status_code in (400, 401, 403):
            raise ServiceError(401, "The catalog credential was refused.")
        if response.is_error:
            raise ServiceError(502, "The data provider could not issue a token.")
        return response.json()
