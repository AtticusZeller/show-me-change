import json


def write_inventory(root, *names, viewer="viewer"):
    nodes = [
        {"nameWithOwner": name, "id": name, "pullRequests": {"totalCount": 1}}
        for name in names
    ]
    page = {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}
    payload = {"data": {"viewer": {"id": viewer, "repositories": page}}}
    (root / "inventory.json").write_text(json.dumps(payload))
