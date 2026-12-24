from datetime import datetime, timedelta, timezone

import requests

from . import httpretry

BASE = "https://graph.microsoft.com/v1.0"


class Graph:
    """Reads messages from the single referral alias mailbox."""

    def __init__(self, cfg, http=None):
        self.cfg = cfg
        self.http = http or requests.Session()
        import msal  # imported here so tests run without msal installed
        self.app = msal.ConfidentialClientApplication(
            cfg.graph_client_id,
            authority=f"https://login.microsoftonline.com/{cfg.graph_tenant_id}",
            client_credential=cfg.graph_client_secret,
        )

    def _token(self):
        result = self.app.acquire_token_for_client(
            scopes=["https://graph.microsoft.com/.default"]
        )
        if "access_token" not in result:
            raise RuntimeError(f"Graph token error: {result.get('error_description')}")
        return result["access_token"]

    def recent_messages(self, minutes=None):
        minutes = minutes or self.cfg.lookback_minutes
        since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        url = f"{BASE}/users/{self.cfg.mailbox}/mailFolders/inbox/messages"
        params = {
            "$filter": f"receivedDateTime ge {since}",
            "$orderby": "receivedDateTime asc",
            "$select": ("id,internetMessageId,conversationId,subject,from,toRecipients,"
                        "ccRecipients,receivedDateTime,body"),
            "$top": 50,
        }
        headers = {
            "Authorization": f"Bearer {self._token()}",
            "Prefer": 'outlook.body-content-type="text"',
        }
        while url:
            r = httpretry.call(lambda: self.http.get(
                url, headers=headers, params=params, timeout=30))
            r.raise_for_status()
            data = r.json()
            for m in data.get("value", []):
                yield self._normalise(m)
            url, params = data.get("@odata.nextLink"), None

    @staticmethod
    def _addr(entry):
        return ((entry or {}).get("emailAddress") or {}).get("address", "") or ""

    @staticmethod
    def _names(m):
        """{lower-case address: display name} for From, To and Cc, where a name is given."""
        out = {}
        entries = [m.get("from")] + list(m.get("toRecipients", [])) + list(m.get("ccRecipients", []))
        for entry in entries:
            e = (entry or {}).get("emailAddress") or {}
            addr, name = (e.get("address") or "").strip().lower(), (e.get("name") or "").strip()
            if addr and name and name.lower() != addr:
                out[addr] = name
        return out

    def _normalise(self, m):
        return {
            "names": self._names(m),
            "id": m["id"],
            "internet_message_id": m.get("internetMessageId") or m["id"],
            "conversation_id": m.get("conversationId", ""),
            "subject": m.get("subject") or "",
            "from": self._addr(m.get("from")),
            "from_name": ((m.get("from") or {}).get("emailAddress") or {}).get("name") or "",
            "to": [self._addr(x) for x in m.get("toRecipients", [])],
            "cc": [self._addr(x) for x in m.get("ccRecipients", [])],
            "received": m.get("receivedDateTime", ""),
            "body": (m.get("body") or {}).get("content", ""),
        }