"""Azure DevOps Server REST access."""
import base64
import getpass
import json
import sys
import urllib.error
import urllib.parse
import urllib.request

from .config import save_pat


def parse_target(arg, default_repo=None):
    """Return (collection_url, project, repo, pr_id) from a PR URL or number."""
    if arg.isdigit():
        if not default_repo:
            sys.exit("A bare PR number needs a saved repo. Use a full PR URL, or save one with\n"
                     "  --add-repo NAME <repo or PR URL>")
        arg = f"{default_repo}/pullrequest/{arg}"
    u = urllib.parse.urlparse(arg)
    parts = [urllib.parse.unquote(p) for p in u.path.split("/") if p]
    try:
        g = parts.index("_git")
        pr_id = int(parts[parts.index("pullrequest") + 1])
        repo = parts[g + 1]
        project = parts[g - 1]
    except (ValueError, IndexError):
        sys.exit("Could not parse that as a pull request URL or number.")
    prefix = "".join("/" + urllib.parse.quote(p) for p in parts[:g - 1])
    return f"{u.scheme}://{u.netloc}{prefix}", project, repo, pr_id


class AuthError(Exception):
    pass


class PostError(Exception):
    pass


class Api:
    def __init__(self, collection, project, repo, pat, version, host, source, env_var="ADO_PAT"):
        q = urllib.parse.quote
        self.root = f"{collection}/{q(project)}/_apis"  # project-level APIs (builds)
        self.base = f"{self.root}/git/repositories/{q(repo)}"
        self.version = version
        self.host = host
        self.source = source  # "environment", "saved" or "prompt"
        self.env_var = env_var
        self.set_pat(pat)

    def set_pat(self, pat):
        self.pat = pat
        token = base64.b64encode(f":{pat}".encode()).decode()
        self.headers = {"Authorization": f"Basic {token}"}

    soft_auth = False  # True for optional extras: a refusal must not prompt for or replace the PAT
    _unsaved = None

    def _commit_pat(self):
        """Save a replacement PAT only once the server has accepted it."""
        if self._unsaved:
            save_pat(self.host, self._unsaved)
            self._unsaved = None

    def reauth(self):
        if self.soft_auth:
            sys.exit("the server refused the saved token for this request")
        if self.source == "web":
            raise PostError("The token was rejected by the server (invalid or expired).")
        if self.source == "environment":
            sys.exit(f"The PAT in {self.env_var} was rejected (invalid or expired). "
                     "Update or unset it.")
        if not sys.stdin.isatty():
            sys.exit("PAT rejected (invalid or expired). Run with --set-pat to replace it.")
        print("The PAT was rejected by the server (expired or revoked).")
        pat = getpass.getpass("New personal access token: ").strip()
        if not pat:
            sys.exit("No token entered. The saved token was left unchanged.")
        self.set_pat(pat)
        if self.source == "saved":
            self._unsaved = pat

    def raw(self, endpoint, /, *, missing_ok=False, root=False, **params):
        """GET under the repository, or under the project's _apis when root=True."""
        try:
            return self._fetch(endpoint, params, missing_ok, root)
        except AuthError:
            self.reauth()
        try:
            body = self._fetch(endpoint, params, missing_ok, root)
        except AuthError:
            sys.exit("The new PAT was also rejected (nothing was saved). Check it has Code (Read) scope.")
        self._commit_pat()
        return body

    def _fetch(self, endpoint, params, missing_ok, root=False):
        params = {**params, "api-version": self.version}
        url = f"{self.root if root else self.base}/{endpoint}?{urllib.parse.urlencode(params)}"
        try:
            req = urllib.request.Request(url, headers=self.headers)
            with urllib.request.urlopen(req, timeout=60) as r:
                if r.status == 203:  # sign-in page returned instead of data
                    raise AuthError
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise AuthError from e
            if e.code == 404 and missing_ok:
                return None
            sys.exit(f"HTTP {e.code} {e.reason} for {url}")
        except urllib.error.URLError as e:
            sys.exit(f"Could not reach server: {e.reason}")

    def fetch_url(self, url, max_bytes):
        """GET an absolute URL on this same server, refusing to read more than max_bytes."""
        if urllib.parse.urlparse(url).netloc != urllib.parse.urlparse(self.base).netloc:
            raise PostError("Refusing to send the token to a different host.")
        for attempt in (1, 2):
            try:
                req = urllib.request.Request(url, headers=self.headers)
                with urllib.request.urlopen(req, timeout=120) as r:
                    if r.status == 203:
                        raise AuthError
                    chunks, total = [], 0
                    while chunk := r.read(1 << 20):
                        total += len(chunk)
                        if total > max_bytes:
                            raise PostError(f"download is over {max_bytes >> 20} MB, skipped")
                        chunks.append(chunk)
                    self._commit_pat()
                    return b"".join(chunks)
            except urllib.error.HTTPError as e:
                if e.code != 401:
                    raise PostError(f"HTTP {e.code} {e.reason}") from e
            except AuthError:
                pass
            except urllib.error.URLError as e:
                raise PostError(f"could not reach server: {e.reason}") from e
            if attempt == 2:
                sys.exit("The new PAT was also rejected.")
            self.reauth()

    def send(self, method, endpoint, body):
        """POST/PATCH JSON. Never retried after a server error, so nothing posts twice."""
        for attempt in (1, 2):
            try:
                return self._send(method, endpoint, body)
            except AuthError:
                if attempt == 2:
                    sys.exit("The new PAT was also rejected.")
                self.reauth()

    def _send(self, method, endpoint, body):
        url = f"{self.base}/{endpoint}?api-version={self.version}"
        req = urllib.request.Request(
            url, data=json.dumps(body).encode(), method=method,
            headers={**self.headers, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                if r.status == 203:
                    raise AuthError
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise AuthError from e
            hint = " (token needs Code (Read & write): run --set-write-pat)" if e.code == 403 else ""
            detail = e.read().decode("utf-8", "replace")[:300]
            raise PostError(f"HTTP {e.code} {e.reason}{hint}: {detail}") from e
        except urllib.error.URLError as e:
            raise PostError(f"Could not reach server: {e.reason}") from e

    def json(self, endpoint, /, **params):
        body = self.raw(endpoint, **params)
        try:
            return json.loads(body)
        except ValueError:
            sys.exit("Response was not JSON. Check the URL and API version.")
