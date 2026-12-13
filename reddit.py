"""Live, app-only access to approved Reddit Data API communities."""
from base64 import b64encode
import json
import re
from urllib.request import Request

from feeds import bounded_response


def communities(value):
    return list(dict.fromkeys(name for name in (item.strip() for item in value.split(","))
                              if re.fullmatch(r"[A-Za-z0-9_]{2,21}", name)))[:12]


def latest(community, client, secret, agent):
    auth = b64encode(f"{client}:{secret}".encode()).decode("ascii")
    token_request = Request("https://www.reddit.com/api/v1/access_token",
                            data=b"grant_type=client_credentials",
                            headers={"Authorization": f"Basic {auth}", "User-Agent": agent})
    token = json.loads(bounded_response(token_request))["access_token"]
    request = Request(f"https://oauth.reddit.com/r/{community}/new?limit=12&raw_json=1",
                      headers={"Authorization": f"Bearer {token}", "User-Agent": agent})
    result = []
    for item in json.loads(bounded_response(request))["data"]["children"]:
        post = item["data"]
        title, path = post["title"].strip(), post.get("permalink", "")
        if title and path.startswith("/r/") and not (post.get("over_18") or post.get("stickied")):
            result.append({"title": title[:280], "url": f"https://www.reddit.com{path}"})
    return result
