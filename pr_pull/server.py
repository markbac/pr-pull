"""Local web UI: serves the viewer on 127.0.0.1 and posts comments upstream from the browser."""
import json
import re
import secrets
import threading
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .analysis import collect
from . import cstdcheck
from .insight import with_local
from .post import check_draft, post_draft
from .providers import PostError, Provider, as_provider, provider_meta
from .pull import combined_local, cstdcheck_config_label, cstdcheck_status_label, pull, run_cstdcheck, write_reports
from .report import thread_views
from .viewer import build_data, render_page

MAX_BODY = 2_000_000


class State:
    """Everything the web handlers share. Handlers run one at a time under `lock`."""

    def __init__(self, provider, *args, analysis=None, cstdcheck_opts=None):
        # Accept both State(provider, pr_id, out, bundle, analysis=None)
        # and the legacy State(api, collection, project, repo, pr_id, version, host, out, bundle, analysis=None).
        if isinstance(provider, Provider):
            pr_id, out, bundle = args[:3]
            if len(args) > 3:
                analysis = args[3]
            self.provider = provider
        else:
            _, project, repo, pr_id, _, _, out, bundle = args[:8]
            if len(args) > 8:
                analysis = args[8]
            self.provider = as_provider(provider, repo_label=f"{project}/{repo}")

        self.pr_id, self.out = pr_id, out
        self.bundle, self.analysis = bundle, analysis
        self.cstdcheck_opts = dict(cstdcheck_opts) if cstdcheck_opts else {}
        self.token = secrets.token_urlsafe(24)  # page and API calls need this
        self.lock = threading.Lock()
        self.write_provider = self.provider.default_write_provider()

    def data(self):
        b = self.bundle
        d = build_data(b["pr"], b["iterations"], b["entries"], b["history"], b["views"],
                       self.provider.repo_label, with_local(b.get("analysis"), combined_local(b)),
                       b.get("stats"), provider=self.provider.name or "ado", about=b.get("about"))
        cs = b.get("cstdcheck") or {}
        d["live"] = {
            "token": self.token,
            "hasWriteToken": self.write_provider is not None,
            "cstdcheck": {
                "available": bool(cs.get("available", cstdcheck.has_c_files(b.get("history")))),
                "ran": bool(cs.get("ran")),
                "source": cs.get("source"),
                "disabled": cs.get("disabled"),
                "count": len(cs.get("findings") or []),
            },
        }
        return d

    def refresh(self):
        """Re-read the PR. New pushes trigger a full pull, otherwise only the comments."""
        b = self.bundle
        iterations = self.provider.list_iterations(self.pr_id)

        def sig(its):
            return [(i["id"], i["commit"]) for i in its]

        if sig(iterations) != sig(b["iterations"]):
            self.bundle = pull(self.provider, self.pr_id, self.out, True, self.analysis,
                               cstdcheck_opts=self.cstdcheck_opts)
            return
        threads = self.provider.list_threads(self.pr_id, iterations[-1]["id"])
        pr = self.provider.get_pr(self.pr_id)
        b.update(pr=pr, threads=threads,
                 raw_pr=self.provider.raw_pr(pr),
                 raw_threads=self.provider.raw_threads(threads),
                 views=thread_views(threads))
        if self.analysis is not None:  # builds may have finished since the last look
            b["analysis"] = collect(self.provider, b["pr"], self.pr_id, iterations, b["entries"],
                                    self.analysis, self.out)
        if isinstance(b.get("about"), dict):
            b["about"]["pulled_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            if isinstance(self.analysis, dict) and (self.analysis.get("config") or {}).get("source"):
                b["about"].setdefault("configs", {})["analysis"] = self.analysis["config"]["source"]
        write_reports(self.out, b)

    def changes(self):
        """What the server has that this page does not, as short phrases."""
        b, items = self.bundle, []
        iterations = self.provider.list_iterations(self.pr_id)
        old = {i["id"]: i["commit"] for i in b["iterations"]}
        pushed = [i["id"] for i in iterations if old.get(i["id"]) != i["commit"]]
        meta = provider_meta(self.provider.name or "ado")
        if pushed:
            items.append(f"{len(pushed)} new push{'es' if len(pushed) > 1 else ''} ({meta['iter']} {pushed[-1]})")
        threads = self.provider.list_threads(self.pr_id, iterations[-1]["id"])
        before = {v["id"]: v for v in b["views"]}
        new_threads = replies = moved = 0
        for v in thread_views(threads):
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
        pr = self.provider.get_pr(self.pr_id)
        if pr.get("status") != b["pr"].get("status"):
            items.append(f"{meta['request']} is now {pr.get('status')}")
        votes = {r["name"]: r["vote"] for r in pr.get("reviewers", [])}
        was_votes = {r["name"]: r["vote"] for r in b["pr"].get("reviewers", [])}
        for who, vote in votes.items():
            if was_votes.get(who) != vote:
                items.append(f"{who}: {vote}")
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
        known = {c["path"] for c in self.bundle["entries"]}
        if path not in known or not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise PostError("Unknown file or commit.")
        data = self.provider.read_file(path, commit)
        if data is None:
            return {"text": None}
        return {"text": None if b"\0" in data else data.decode("utf-8", "replace")}

    def api_cstdcheck(self, body):
        """Run or re-run the built-in C coding standards checker on demand from the UI."""
        b = self.bundle
        if not cstdcheck.has_c_files(b.get("history")):
            raise PostError("No C or header files in this PR to check.")
        self.cstdcheck_opts = {**self.cstdcheck_opts, "enabled": True}
        try:
            res = run_cstdcheck(
                self.provider, b["pr"], b["iterations"], b["history"],
                cstdcheck_opts=self.cstdcheck_opts, force=True,
            )
        except cstdcheck.ConfigError as e:
            raise PostError(str(e))
        if res.get("error"):
            raise PostError(res["error"])
        b["cstdcheck"] = res
        if isinstance(b.get("about"), dict):
            b["about"].setdefault("configs", {})["cstdcheck"] = cstdcheck_config_label(res)
            b["about"]["cstdcheck_ran"] = bool(res.get("ran"))
            b["about"]["cstdcheck_status"] = cstdcheck_status_label(res)
        write_reports(self.out, b)
        return self.data()

    def api_token(self, body):
        token = body.get("token")
        if not isinstance(token, str) or not token.strip():
            raise PostError("Enter a token.")
        self.write_provider = self.provider.with_write_token(
            token.strip(), remember=body.get("remember") is True, verify_pr_id=self.pr_id)
        return {"ok": True}

    def api_post(self, body):
        if self.write_provider is None:
            raise PostError("Enter a write token first.")
        drafts = body.get("drafts")
        if not isinstance(drafts, list) or not drafts or len(drafts) > 200:
            raise PostError("Nothing to post.")
        threads = {t["id"]: t for t in self.write_provider.list_threads(self.pr_id, 0)}
        statuses = self.provider.valid_statuses or None
        results = []
        with self.write_provider.post_session(self.pr_id):
            for d in drafts:
                error = check_draft(d, statuses=statuses,
                                    string_thread_ids=self.provider.string_thread_ids)
                partial = False
                if not error and d["kind"] == "reply" and d["threadId"] not in threads:
                    error = "Thread not found on this PR."
                if not error:
                    try:
                        post_draft(self.write_provider, self.pr_id, d, threads)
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
                     "/api/changes": state.api_changes, "/api/cstdcheck": state.api_cstdcheck}.get(path)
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


def serve(provider, pr_id, out, bundle, port, open_browser, analysis=None, cstdcheck_opts=None):
    provider = as_provider(provider)
    provider.set_web_mode()  # an expired read token is reported in the page, not prompted for
    state = State(provider, pr_id, out, bundle, analysis=analysis, cstdcheck_opts=cstdcheck_opts)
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
