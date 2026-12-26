# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import json
import os
from http.client import HTTPException, HTTPSConnection
from typing import Mapping


def notification(env: Mapping[str, str]) -> dict[str, object]:
    status = env["NOTIFICATION_STATUS"]
    if status not in {"success", "failure", "cancelled", "skipped"}:
        raise SystemExit("Expected success, failure, cancelled or skipped.")
    channel = env["SLACK_CHANNEL_ID"].strip()
    if not channel:
        raise SystemExit("Missing Slack channel ID.")
    details = env["NOTIFICATION_MESSAGE"]
    if len(details) > 3000:
        raise SystemExit("Slack message exceeds 3000 characters.")

    repo = env["GITHUB_REPOSITORY"]
    url = f"{env['GITHUB_SERVER_URL']}/{repo}/actions/runs/{env['GITHUB_RUN_ID']}"
    title = f"{env['GITHUB_WORKFLOW']} #{env['GITHUB_RUN_NUMBER']} · {status}"
    context = f"{repo} · {env['GITHUB_REF_NAME']} · {env['GITHUB_SHA'][:7]}"
    blocks: list[dict[str, object]] = [
        {
            "type": "section",
            "text": {"type": "plain_text", "text": f"{title}\n{context}"},
        }
    ]
    if details.strip():
        blocks.append({"type": "section", "text": {"type": "plain_text", "text": details}})
    blocks.append({"type": "context", "elements": [
        {"type": "mrkdwn", "text": f"<{url}|View workflow run>"}
    ]})
    return {
        "channel": channel,
        "text": f"{title} · {context}\n{details}\n{url}",
        "mrkdwn": False,
        "unfurl_links": False,
        "unfurl_media": False,
        "blocks": blocks,
    }


def main() -> None:
    token = os.environ["SLACK_BOT_TOKEN"].strip()
    if not token:
        raise SystemExit("Missing Slack bot token.")
    body = json.dumps(notification(os.environ))
    connection = HTTPSConnection("slack.com", timeout=15)
    try:
        connection.request("POST", "/api/chat.postMessage", body, {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        })
        response = connection.getresponse()
        if response.status != 200:
            raise SystemExit(f"Slack returned HTTP {response.status}.")
        result = json.load(response)
    except (HTTPException, OSError, ValueError):
        raise SystemExit("Slack request failed or returned an invalid response.") from None
    finally:
        connection.close()
    if not isinstance(result, dict) or result.get("ok") is not True:
        error = result.get("error") if isinstance(result, dict) else None
        raise SystemExit(f"Slack rejected the notification ({error or 'unknown_error'}).")


if __name__ == "__main__":
    main()
