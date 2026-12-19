"""Local web UI: serves the viewer on 127.0.0.1 and posts comments upstream from the browser."""
import json
import os
import re
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .analysis import collect
from .insight import with_local
from .api import Api, PostError
from .config import load_pat, save_pat
from .post import check_draft, post_draft
from .pull import pull, write_reports
from .report import thread_views
from .versions import source_version
from .viewer import build_data, render_page

MAX_BODY = 2_000_000


class State:
    """Everything the web handlers share. Handlers run one at a time under `lock`."""

    def __init__(self, api, collection, project, repo, pr_id, version, host, out, bundle,
                 analysis=None):
        self.api, self.collection, self.project, self.repo = api, collection, project, repo
        self.pr_id, self.version, self.host, self.out = pr_id, version, host, out
        self.bundle, self.analysis = bundle, analysis
        self.token = secrets.token_urlsafe(24)  # page and API calls need this
        self.lock = threading.Lock()
        self.write_api = None
        # a separate write token if there is one, otherwise the main token
        self.set_write_token(os.environ.get("ADO_PAT_WRITE") or load_pat(host + "#write")
                             or api.pat)

    def _api(self, pat):
        # source "web": a rejected token is reported to the browser, never prompted for
        return Api(self.collection, self.project, self.repo, pat, self.version,
                   self.host + "#write", "web", "ADO_PAT_WRITE")

    def set_write_token(self, pat):
        self.write_api = self._api(pat) if pat else None

    def data(self):
        b = self.bundle
        d = build_data(b["pr"], b["iterations"], b["entries"], b["history"], b["views"],
                       f"{self.project}/{self.repo}", with_local(b.get("analysis"), b.get("local")),
                       b.get("stats"))
        d["live"] = {"token": self.token, "hasWriteToken": self.write_api is not None}
        return d

    def refresh(self):
        """Re-read the PR. New pushes trigger a full pull, otherwise only the comments."""
        b = self.bundle
        iterations = self.api.json(f"pullRequests/{self.pr_id}/iterations")["value"]

        def sig(its):
            return [(i["id"], (i.get("sourceRefCommit") or {}).get("commitId")) for i in its]

        if sig(iterations) != sig(b["iterations"]):
            self.bundle = pull(self.api, self.pr_id, self.out, True, self.analysis)
            return
        threads = self.api.json(f"pullRequests/{self.pr_id}/threads")["value"]
        b.update(pr=self.api.json(f"pullRequests/{self.pr_id}"), threads=threads,
                 views=thread_views(threads, iterations[-1]["id"]))
        if self.analysis is not None:  # builds may have finished since the last look
            b["analysis"] = collect(self.api, b["pr"], self.pr_id, iterations, b["entries"],
                                    self.analysis, self.out)
        write_reports(self.out, b)

    VOTES = {10: "approved", 5: "approved with suggestions", 0: "no vote", -5: "waiting for the author", -10: "rejected"}

    def changes(self):
        """What the server has that this page does not, as short phrases. Three small requests."""
        b, items = self.bundle, []
        iterations = self.api.json(f"pullRequests/{self.pr_id}/iterations")["value"]
        old = {i["id"]: (i.get("sourceRefCommit") or {}).get("commitId") for i in b["iterations"]}
        pushed = [i["id"] for i in iterations if old.get(i["id"]) != (i.get("sourceRefCommit") or {}).get("commitId")]
        if pushed:
            items.append(f"{len(pushed)} new push{'es' if len(pushed) > 1 else ''} (iteration {pushed[-1]})")
        threads = self.api.json(f"pullRequests/{self.pr_id}/threads")["value"]
        before = {v["id"]: v for v in b["views"]}
        new_threads = replies = moved = 0
        for v in thread_views(threads, iterations[-1]["id"]):
            was = before.get(v["id"])
            if was is None:
                new_threads += 1
                continue
            replies += max(0, len(v["comments"]) - len(was["comments"]))
            moved += v["status"] != was["status"]
        if new_threads:
            items.append(f"{new_threads} new comment thread{'s' if new_threads > 1 else ''}")
        if replies:
            items.append(f"{replies} new repl{'ies' if replies > 1 else 'y'}")
        if moved:
            items.append(f"{moved} thread status change{'s' if moved > 1 else ''}")
        pr = self.api.json(f"pullRequests/{self.pr_id}")
        if pr.get("status") != b["pr"].get("status"):
            items.append(f"PR is now {pr.get('status')}")
        votes = {r.get("displayName"): r.get("vote", 0) for r in pr.get("reviewers", [])}
        was_votes = {r.get("displayName"): r.get("vote", 0) for r in b["pr"].get("reviewers", [])}
        for who, vote in votes.items():
            if was_votes.get(who, 0) != vote:
                items.append(f"{who}: {self.VOTES.get(vote, vote)}")
        return items

    # ----- API routes: each takes the JSON body and returns a JSON-able result -----
    def api_changes(self, body):
        return {"items": self.changes()}

    def api_refresh(self, body):
        try:
            items = self.changes()
        except (PostError, SystemExit):
            items = []
        self.refresh()
        d = self.data()
        d["live"]["pulled"] = items
        return d

    def api_fileat(self, body):
        """Text of one of the PR's files at a commit, for comparing with the PR."""
        path, commit = body.get("path"), body.get("commit")
        known = {c["item"]["path"] for c in self.bundle["entries"]}
        if path not in known or not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise PostError("Unknown file or commit.")
        data = source_version(self.api, path, commit)
        if data is None:
            return {"text": None}
        return {"text": None if b"\0" in data else data.decode("utf-8", "replace")}

    def api_token(self, body):
        token = body.get("token")
        if not isinstance(token, str) or not token.strip():
            raise PostError("Enter a token.")
        token = token.strip()
        self._api(token).json(f"pullRequests/{self.pr_id}/threads")  # rejected -> PostError
        self.set_write_token(token)
        if body.get("remember") is True:
            save_pat(self.host + "#write", token)
        return {"ok": True}

    def api_post(self, body):
        if self.write_api is None:
            raise PostError("Enter a write token first.")
        drafts = body.get("drafts")
        if not isinstance(drafts, list) or not drafts or len(drafts) > 200:
            raise PostError("Nothing to post.")
        threads = {t["id"]: t for t in
                   self.write_api.json(f"pullRequests/{self.pr_id}/threads")["value"]}
        results = []
        for d in drafts:
            error, partial = check_draft(d), False
            if not error and d["kind"] == "reply" and d["threadId"] not in threads:
                error = "Thread not found on this PR."
            if not error:
                try:
                    post_draft(self.write_api, self.pr_id, d, threads)
                except PostError as e:
                    error, partial = str(e), bool(getattr(e, "partial", False))
            results.append({"ok": error is None, "error": error, "partial": partial})
        try:
            self.refresh()
        except (PostError, SystemExit):
            pass  # posted fine; the browser can refresh again
        return {"results": results, "data": self.data()}


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _local_only(self):
            port = self.server.server_address[1]
            hosts = (f"127.0.0.1:{port}", f"localhost:{port}")
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in hosts and (
                origin is None or origin in [f"http://{h}" for h in hosts])

        def _send(self, code, body, ctype="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            given = parse_qs(u.query).get("t", [""])[0]
            if not (self._local_only() and u.path == "/"
                    and secrets.compare_digest(given, state.token)):
                return self._send(404, b"Not found", "text/plain")
            with state.lock:
                page = render_page(state.data())
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")

        def do_POST(self):
            if not (self._local_only() and secrets.compare_digest(
                    self.headers.get("X-Token") or "", state.token)):
                return self._send(403, {"error": "Forbidden"})
            path = urlparse(self.path).path
            if path == "/api/quit":
                self._send(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            route = {"/api/post": state.api_post, "/api/token": state.api_token,
                     "/api/refresh": state.api_refresh, "/api/fileat": state.api_fileat,
                     "/api/changes": state.api_changes}.get(path)
            length = int(self.headers.get("Content-Length") or 0)
            if route is None:
                return self._send(404, {"error": "Not found"})
            if length > MAX_BODY:
                return self._send(413, {"error": "Request too large"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                with state.lock:
                    result = route(body if isinstance(body, dict) else {})
            except ValueError:
                return self._send(400, {"error": "Bad request"})
            except PostError as e:
                return self._send(400, {"error": str(e)})
            except SystemExit as e:  # the API helpers exit on server errors
                return self._send(502, {"error": str(e)})
            self._send(200, result)

    return Handler


def serve(api, collection, project, repo, pr_id, version, host, out, bundle, port, open_browser,
          analysis=None):
    api.source = "web"  # an expired read token is reported in the page, not prompted for
    state = State(api, collection, project, repo, pr_id, version, host, out, bundle, analysis)
    for candidate in range(port, port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate), make_handler(state))
            break
        except OSError:
            continue
    else:
        raise SystemExit(f"No free port between {port} and {port + 19}.")
    url = f"http://127.0.0.1:{server.server_address[1]}/?t={state.token}"
    print(f"\nPR {pr_id} is at {url}\nPress Ctrl+C here, or use Quit server in the page, to stop.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        print("Server stopped.")
