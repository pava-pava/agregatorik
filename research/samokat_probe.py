"""Read-only, unauthenticated Samokat MCP discovery. Run with python3 -m research.samokat_probe."""
import http.client
import json
import re
from urllib import error, request

MCP = "https://ai.samokat.ru/mcp"
PRM = "https://ai.samokat.ru/.well-known/oauth-protected-resource/mcp"
ISSUER = "https://auth.samokat.ru"
AS_METADATA = ISSUER + "/.well-known/oauth-authorization-server"
URLS = (MCP, PRM, AS_METADATA)
SCOPE = "mcp.samokat.showcase:view"


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = request.build_opener(NoRedirect)


def fetch(url, data=None):
    if url not in URLS:
        return None, {}, b"", "URL вне разрешённой области"
    headers = {"Accept": "application/json, text/event-stream" if data else "application/json"}
    if data:
        headers["Content-Type"] = "application/json"
    req = request.Request(url, data=data, headers=headers)
    try:
        try:
            response = OPENER.open(req, timeout=15)
        except error.HTTPError as exc:
            response = exc
        with response:
            return response.status, response.headers, response.read(262144), None
    except (OSError, error.URLError, ValueError, http.client.HTTPException) as exc:
        # Never print exception text, URLs, response bodies or credentials.
        reason = exc.reason if isinstance(exc, error.URLError) else exc
        return None, {}, b"", f"{type(reason).__name__} errno={getattr(reason, 'errno', None)}"


def document(url):
    status, _, body, failure = fetch(url)
    print("metadata", "PRM" if url == PRM else "AS", "HTTP", status, "failure", failure)
    if status != 200:
        return {}
    try:
        obj = json.loads(body)
        return obj if isinstance(obj, dict) else {}
    except (ValueError, UnicodeError):
        print("metadata: invalid JSON")
        return {}


def main():
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                                     "clientInfo": {"name": "agregatorik-probe", "version": "0.1"}}}).encode()
    status, headers, _, failure = fetch(MCP, payload)
    challenge = headers.get("WWW-Authenticate", "")
    print("initialize HTTP", status, "failure", failure, "authentication challenge", bool(challenge))
    match = re.search(r'(?:^|[ ,])resource_metadata="([^"]+)"', challenge, re.I)
    resource_url = PRM
    print("Bearer challenge", bool(re.search(r"(?:^|,\s*)Bearer(?:\s|$)", challenge, re.I)),
          "PRM link matches", match.group(1) == resource_url if match else "unknown")
    resource = document(resource_url)
    scopes = resource.get("scopes_supported")
    print("resource matches", resource.get("resource") == MCP if "resource" in resource else "unknown",
          "showcase scope", SCOPE in scopes if isinstance(scopes, list) else "unknown")
    issuer = ISSUER
    servers = resource.get("authorization_servers")
    print("issuer advertised", issuer in [s.rstrip("/") for s in servers if isinstance(s, str)]
          if isinstance(servers, list) else "unknown")
    metadata = document(AS_METADATA)
    methods = metadata.get("code_challenge_methods_supported")
    scopes = metadata.get("scopes_supported")
    print("issuer matches", metadata["issuer"].rstrip("/") == issuer
          if isinstance(metadata.get("issuer"), str) else "unknown",
          "client metadata document supported", metadata["client_id_metadata_document_supported"]
          if isinstance(metadata.get("client_id_metadata_document_supported"), bool) else "unknown",
          "registration endpoint advertised", bool(metadata.get("registration_endpoint")) if metadata else "unknown",
          "PKCE S256", "S256" in methods if isinstance(methods, list) else "unknown",
          "showcase scope", SCOPE in scopes if isinstance(scopes, list) else "unknown")


if __name__ == "__main__":
    main()
