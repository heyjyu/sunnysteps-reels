#!/usr/bin/env python3
"""
Standalone GitHub Actions Buffer IG Queue Auto-Refiller (@sunnysteps.math).
Runs daily at 14:30 UTC (23:30 KST, 30 min after 14:00Z IG Reel publishes).
Zero third-party deps (Python stdlib only), zero local secrets!
"""
import json
import os
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = "https://api.buffer.com"
LEGACY_ORG = "6aa9176011e35f0029292366"
TARGET_HANDLE = "sunnysteps.math"
QUEUE_FILE = Path(__file__).with_name("staged_buffer_queue.json")


def gql(token: str, query: str, variables=None) -> dict:
    body = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")
    req = urllib.request.Request(
        API, data=body,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": "SunnyStepsBufferRefill/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("errors"):
        raise RuntimeError(f"GraphQL error: {data['errors']}")
    return data.get("data", {})


def resolve_channel(token: str):
    orgs = gql(token, "query { account { organizations { id name } } }").get("account", {}).get("organizations", [])
    if not orgs:
        raise RuntimeError("No organizations found")
    org_id = orgs[0]["id"]
    if org_id == LEGACY_ORG:
        raise RuntimeError("Refusing to run against legacy org")
    q = "query GetChannels($input: ChannelsInput!) { channels(input: $input) { id name service } }"
    chs = gql(token, q, {"input": {"organizationId": org_id}}).get("channels", [])
    if any((c.get("name") or "").lower() == "leehyun_calc" for c in chs):
        raise RuntimeError("Refusing to run against leehyun_calc account")
    igs = [c for c in chs if c.get("service") == "instagram"]
    chosen = next((c for c in igs if (c.get("name") or "").lower() == TARGET_HANDLE), None) or next((c for c in igs if "sunnysteps" in (c.get("name") or "").lower()), None)
    if not chosen:
        raise RuntimeError(f"Channel @{TARGET_HANDLE} not found")
    return org_id, chosen["id"], chosen["name"]


def list_posts(token: str, org_id: str, ch_id: str, statuses):
    q = """
    query GetPosts($input: PostsInput!, $first: Int, $after: String) {
      posts(input: $input, first: $first, after: $after) {
        edges { node { id status dueAt assets { __typename ... on VideoAsset { source } } } }
        pageInfo { hasNextPage endCursor }
      }
    }
    """
    out, cursor = [], None
    while True:
        vars_ = {"input": {"organizationId": org_id, "filter": {"channelIds": [ch_id], "status": statuses}}, "first": 50}
        if cursor:
            vars_["after"] = cursor
        d = gql(token, q, vars_).get("posts", {})
        for e in d.get("edges", []):
            out.append(e["node"])
        pi = d.get("pageInfo", {})
        if not pi.get("hasNextPage"):
            break
        cursor = pi.get("endCursor")
    return out


def main():
    token = os.environ.get("SUNNYSTEPS_BUFFER_TOKEN", "").strip()
    if not token:
        raise RuntimeError("Missing SUNNYSTEPS_BUFFER_TOKEN secret")
    org_id, ch_id, ch_name = resolve_channel(token)
    sched = list_posts(token, org_id, ch_id, ["scheduled"])
    sent = list_posts(token, org_id, ch_id, ["sent"])
    print(f"Channel @{ch_name} | scheduled={len(sched)}/10 | sent={len(sent)}")

    open_slots = 10 - len(sched)
    if open_slots <= 0:
        print("Queue is 10/10 full. Nothing to refill today.")
        return

    seen_files = set()
    used_dues = set()
    for p in sched + sent:
        if p.get("status") == "scheduled" and p.get("dueAt"):
            used_dues.add(p["dueAt"])
        for a in (p.get("assets") or []):
            if a.get("source"):
                seen_files.add(a["source"].split("/")[-1].split("?")[0])

    queue = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    candidate_dues = [d for d in queue.get("due_slots", []) if d not in used_dues and datetime.fromisoformat(d.replace("Z", "+00:00")) > now]
    mut = """
    mutation CreatePost($input: CreatePostInput!) {
      createPost(input: $input) {
        __typename
        ... on PostActionSuccess { post { id status dueAt } }
        ... on MutationError { message }
      }
    }
    """
    added = 0
    for item in queue.get("items", []):
        if added >= open_slots or not candidate_dues:
            break
        fn = item["video_url"].split("/")[-1]
        if fn in seen_files:
            print(f"SKIP already scheduled/sent: {fn}")
            continue
        due = candidate_dues.pop(0)
        payload = {
            "channelId": ch_id,
            "mode": "customScheduled",
            "schedulingType": "automatic",
            "needsApproval": False,
            "text": item["caption"],
            "dueAt": due,
            "assets": [{"video": {"url": item["video_url"]}}],
            "metadata": {"instagram": {"type": "reel", "shouldShareToFeed": True}},
        }
        res = gql(token, mut, {"input": payload}).get("createPost", {})
        if res.get("__typename") == "PostActionSuccess":
            pinfo = res.get("post", {})
            print(f"SCHEDULED [{item['slug']}] -> {due} | id={pinfo.get('id')}")
            added += 1
            seen_files.add(fn)
        else:
            print(f"ERROR [{item['slug']}]: {res.get('message')}")
            raise RuntimeError(f"Buffer schedule failed: {res}")

    final_cnt = len(list_posts(token, org_id, ch_id, ["scheduled"]))
    print(f"Done. Added={added} | Final scheduled={final_cnt}/10")


if __name__ == "__main__":
    main()
