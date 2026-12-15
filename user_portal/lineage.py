"""A table's lineage across producers, from the table-property conventions of the tables themselves.

dbt and Machine Learning write `lineage.inputs` on the tables they write; Ingestion and Replication
write `lineage.source`, the source system a chain starts at (contracts/bridge/v1/table-properties.md).
Every table is read with the caller's own grants: one they cannot read is a node without details.
"""

MAX_DEPTH = 10
# Table reads to follow inputs upstream, and tables read to find the ones downstream, in one call.
READ_LIMIT = 200
SCAN_TABLES = 500
SCAN_NAMESPACES = 200


def node_id(database, namespace, name):
    return ".".join([database, *namespace, name])


def table_node(database, namespace, name, found, depth):
    """A table as the caller may see it; without details when `found` is None."""
    return {
        "id": node_id(database, namespace, name), "kind": "table", "database": database,
        "databaseName": found["databaseName"] if found else None, "namespace": list(namespace), "name": name,
        "visible": found is not None, "depth": depth,
        "producer": found["producer"] if found else None,
        "sourceSystem": found["sourceSystem"] if found else None,
        "inputsTruncated": found["inputsTruncated"] if found else False,
    }


async def table_lineage(start, direction, depth, *, read, namespace_contents, databases):
    """The lineage graph of `start` ({database, namespace, name}), `depth` steps in `direction`.

    `read(database, namespace, name)` returns a table's lineage data or None when the caller cannot
    read it; `namespace_contents(database, parent)` returns (child namespaces, tables) of one of the
    caller's databases; `databases` are the readable databases to search for downstream tables.
    """
    cache, notes = {}, []
    nodes, edges = {}, {}

    async def load(database, namespace, name):
        key = node_id(database, namespace, name)
        if key not in cache:
            cache[key] = await read(database, namespace, name)
        return cache[key]

    found = await load(start["database"], start["namespace"], start["name"])
    if found is None:
        return None
    root = table_node(start["database"], start["namespace"], start["name"], found, 0)
    nodes[root["id"]] = root

    if direction in ("upstream", "both"):
        frontier, reads, unread = [root["id"]], 0, 0
        for level in range(1, depth + 1):
            following = []
            for child in frontier:
                for item in cache[child]["inputs"]:
                    key = node_id(item["database"], item["namespace"], item["name"])
                    if key not in nodes:
                        if key not in cache and reads >= READ_LIMIT:
                            unread += 1
                            continue
                        reads += key not in cache
                        data = await load(item["database"], item["namespace"], item["name"])
                        nodes[key] = table_node(item["database"], item["namespace"], item["name"], data, level)
                        if data is not None:
                            following.append(key)
                    edges[(key, child)] = None
            frontier = following
        beyond = sum(1 for key in frontier if cache[key]["inputs"])
        if beyond:
            notes.append(f"Stopped at depth {depth}: {beyond} table(s) there have inputs that were not followed.")
        if unread:
            notes.append(f"Read {READ_LIMIT} tables upstream, the most for one call: {unread} input(s) were left out.")
        if any(n["inputsTruncated"] for n in nodes.values()):
            notes.append("A producer recorded only the first 50 inputs of a table (inputsTruncated).")
        # Where a chain starts: the source system a table was loaded from.
        for node in list(nodes.values()):
            system = node["sourceSystem"]
            if system:
                key = f"source-system:{system['type']}:{system['name']}"
                nodes.setdefault(key, {"id": key, "kind": "source-system", **system, "depth": node["depth"] + 1})
                edges[(key, node["id"])] = None

    searched = None
    if direction in ("downstream", "both"):
        readers, scanned, listed, complete, searched_databases = {}, 0, 0, True, 0
        for info in databases:
            if not complete:
                break
            searched_databases += 1
            if info.get("shared"):
                tables = [(o["namespace"], o["name"]) for o in info["sharedObjects"] if o["kind"] == "table"]
            else:
                tables, queue = [], [[]]
                while queue:
                    if listed >= SCAN_NAMESPACES:
                        complete = False
                        break
                    parent = queue.pop(0)
                    listed += 1
                    children, found_tables = await namespace_contents(info["id"], parent)
                    queue.extend(children)
                    tables.extend(found_tables)
            for namespace, name in tables:
                if scanned >= SCAN_TABLES:
                    complete = False
                    break
                key = node_id(info["id"], namespace, name)
                scanned += key not in cache
                data = await load(info["id"], namespace, name)
                for item in data["inputs"] if data else []:
                    readers.setdefault(node_id(item["database"], item["namespace"], item["name"]), []).append(
                        (key, info["id"], namespace, name))
        searched = {"databases": searched_databases, "tables": scanned, "complete": complete}
        if not complete:
            notes.append(f"Searched {scanned} tables in {listed} namespaces, the most for one call: tables that read "
                         "these may be missing downstream.")
        frontier = [root["id"]]
        for level in range(1, depth + 1):
            following = []
            for parent in frontier:
                for key, database, namespace, name in readers.get(parent, []):
                    if key not in nodes:
                        nodes[key] = table_node(database, namespace, name, cache[key], level)
                        following.append(key)
                    edges[(parent, key)] = None
            frontier = following
        beyond = sum(1 for key in frontier if readers.get(key))
        if beyond:
            notes.append(f"Stopped at depth {depth}: {beyond} table(s) there are read by tables that were not followed.")

    return {
        "table": {"database": start["database"], "namespace": list(start["namespace"]), "name": start["name"]},
        "direction": direction, "depth": depth,
        "nodes": list(nodes.values()),
        "edges": [{"from": a, "to": b} for a, b in edges],
        "truncated": bool(notes), "notes": notes, "searched": searched,
    }
