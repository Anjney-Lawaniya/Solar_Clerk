"""Suite 14, part B: the frontend, the git history and the dependency tree.

A public repository and a public page are readable by anyone, so anything secret in
either is already leaked. These probes read the built bundle, every commit's diff, the
page's own markup and the npm audit report, and say what is in there.

The bundle is built here if it is not already, because scanning a stale dist/ would
answer a question about an old commit.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .common import (check, flaw, read_text, run_command, scan_secrets, which)


def _dist(ctx):
    """The built page, built now if it is missing."""
    web = ctx.repo / "web"
    dist = web / "dist"
    if (dist / "index.html").exists():
        return dist, "already built"
    npm = which("npm")
    if not npm:
        return None, "npm not on PATH"
    if not (web / "node_modules").exists():
        install = run_command([npm, "ci", "--no-audit", "--no-fund"], cwd=web,
                              timeout=600)
        if install["exit"] != 0:
            return None, "npm ci failed: " + (install["stderr"] or install["error"])[:200]
    built = run_command([npm, "run", "build"], cwd=web, timeout=600)
    if built["exit"] != 0:
        return None, "npm run build failed: " + (built["stderr"] or built["error"])[:200]
    return (dist if (dist / "index.html").exists() else None), "built for this run"


def _bundle_text(dist) -> str:
    parts = []
    for path in sorted(dist.rglob("*")):
        if path.suffix.lower() in (".js", ".html", ".css", ".json", ".map"):
            parts.append(read_text(path))
    return "\n".join(parts)


def run(ctx, rec):
    dist, note = _dist(ctx)

    def secrets_in_bundle():
        if dist is None:
            from ...harness.probe import Skip

            raise Skip("no built bundle to scan: " + note)
        text = _bundle_text(dist)
        hits = scan_secrets(text)
        named = [hit for hit in hits if "test" not in hit["sample"].lower()]
        return {"actual": {"bytes_scanned": len(text), "hits": hits,
                           "build": note},
                "checks": [
                    check("the bundle exists and was scanned", len(text) > 1000,
                          len(text)),
                    check("no access key, secret key, private key or bearer token is in "
                          "the built page", named == [], named),
                ]}

    rec.probe("sec/no_secret_in_bundle",
              claim="The built page carries no AWS key, private key or bearer token: "
                    "everything in it is public.",
              request={"path": "web/dist", "scan": ["*.js", "*.html", "*.css", "*.json"],
                       "patterns": ["AKIA…", "aws_secret_access_key", "PRIVATE KEY",
                                    "ghp_…", "xox…-", "Authorization: Bearer …"]},
              expected={"hits": []},
              pass_condition=["the scan finds no secret-shaped string"],
              severity="critical", run=secrets_in_bundle)

    def inline_and_eval():
        if dist is None:
            from ...harness.probe import Skip

            raise Skip("no built bundle to scan: " + note)
        scripts = [read_text(path) for path in dist.rglob("*.js")]
        html = read_text(dist / "index.html")
        inline = [tag for tag in re.findall(r"<script\b[^>]*>", html)
                  if "src=" not in tag]
        calls = {}
        for name, pattern in (("eval(", r"\beval\s*\("),
                              ("new Function(", r"new\s+Function\s*\("),
                              ("document.write(", r"document\.write\s*\(")):
            calls[name] = sum(len(re.findall(pattern, text)) for text in scripts)
        return {"actual": {"js_files": len(scripts), "inline_scripts": inline,
                           "dangerous_calls": calls},
                "checks": [
                    check("the page has no inline script block", inline == [], inline),
                    check("the bundle never calls eval", calls["eval("] == 0, calls),
                    check("the bundle never builds a function from a string",
                          calls["new Function("] == 0, calls),
                    check("the bundle never calls document.write",
                          calls["document.write("] == 0, calls),
                ]}

    rec.probe("sec/no_eval_no_inline_script",
              claim="The page runs no inline script and the bundle evaluates no string "
                    "as code, so injected text cannot become script.",
              request={"path": "web/dist", "scan": ["<script> without src", "eval(",
                                                    "new Function(", "document.write("]},
              expected={"inline_scripts": [], "eval": 0, "new Function": 0,
                        "document.write": 0},
              pass_condition=["no inline script", "no eval, no new Function, no "
                              "document.write"],
              severity="high", run=inline_and_eval)

    def html_sinks():
        sources = {path.name: read_text(path)
                   for path in sorted((ctx.repo / "web" / "src").glob("*.ts"))}
        hits = {}
        for name, text in sources.items():
            found = [call for call in ("innerHTML", "outerHTML", "insertAdjacentHTML",
                                       "document.write", "eval(")
                     if call in text]
            if found:
                hits[name] = found
        return {"actual": {"files": sorted(sources), "sinks": hits},
                "checks": [
                    check("no source file writes markup from a string", hits == {}, hits),
                ]}

    rec.probe("sec/no_html_injection_sink",
              claim="The page fills its panels with textContent, never innerHTML, so a "
                    "CSV row or an extracted date cannot become markup.",
              request={"path": "web/src/*.ts", "scan": ["innerHTML", "outerHTML",
                                                        "insertAdjacentHTML"]},
              expected={"sinks": {}},
              pass_condition=["no file assigns HTML from a string"],
              severity="high", run=html_sinks)

    def csp_on_page():
        if dist is None:
            from ...harness.probe import Skip

            raise Skip("no built bundle to read: " + note)
        html = read_text(dist / "index.html")
        meta = re.findall(r"<meta[^>]+http-equiv=[\"']Content-Security-Policy[\"'][^>]*>",
                          html, re.I)
        return {"actual": {"csp_meta": meta},
                "checks": [
                    check("the page declares a Content-Security-Policy", bool(meta), meta),
                ],
                "flaws": [flaw("the page ships no Content-Security-Policy and GitHub "
                               "Pages cannot send one, so the only defence against an "
                               "injected script is that no sink exists", not meta)]}

    rec.probe("sec/page_has_csp",
              claim="The public page declares a Content-Security-Policy, so a script "
                    "that gets into it from anywhere else is still refused.",
              request={"file": "web/dist/index.html", "look_for": "meta http-equiv="
                        "Content-Security-Policy"},
              expected={"csp_meta": "present"},
              pass_condition=["a CSP meta tag is present"],
              severity="medium", run=csp_on_page)

    def api_headers():
        answer = ctx.client.request("GET", "/v1/health")
        head = answer["headers"]
        wanted = {"x-content-type-options": "nosniff",
                  "referrer-policy": None,
                  "content-security-policy": None}
        return {"actual": {"headers": sorted(head),
                           "x_content_type_options": head.get("x-content-type-options"),
                           "csp": head.get("content-security-policy"),
                           "cache_control": head.get("cache-control")},
                "checks": [
                    check("the API sends X-Content-Type-Options: nosniff",
                          head.get("x-content-type-options") == "nosniff",
                          head.get("x-content-type-options")),
                ],
                "flaws": [flaw("the JSON API sends no X-Content-Type-Options, "
                               "Referrer-Policy or CSP header; it relies on the browser "
                               "honouring Content-Type alone",
                               head.get("x-content-type-options") != "nosniff")]}

    rec.probe("sec/api_security_headers",
              claim="The API sends the headers that stop a browser from reinterpreting "
                    "its responses.",
              request={"method": "GET", "path": "/v1/health"},
              expected={"x-content-type-options": "nosniff"},
              pass_condition=["X-Content-Type-Options is nosniff"],
              severity="low", run=api_headers)

    def git_history():
        git = which("git")
        if not git:
            from ...harness.probe import Skip

            raise Skip("git is not on PATH")
        log = run_command([git, "-C", str(ctx.repo), "log", "-p", "--all"], timeout=300)
        text = log["stdout"]
        hits = scan_secrets(text)
        commits = run_command([git, "-C", str(ctx.repo), "rev-list", "--all"], timeout=60)
        count = len([line for line in commits["stdout"].splitlines() if line.strip()])
        dummy = [hit for hit in hits if "=test" in hit["sample"]
                 or '"test"' in hit["sample"]]
        real = [hit for hit in hits if hit not in dummy]
        return {"actual": {"commits": count, "bytes_scanned": len(text),
                           "hits": hits, "dummy_localstack_credentials": len(dummy),
                           "real": real},
                "checks": [
                    check("the history was readable and scanned",
                          count > 0 and len(text) > 1000,
                          {"commits": count, "bytes": len(text)}),
                    check("no real secret is in the git history", real == [], real),
                ],
                "flaws": [flaw("the history contains the literal LocalStack dummy "
                               "credentials (aws_secret_access_key=\"test\"), which are "
                               "not secrets but will trip any naive secret scanner a "
                               "judge runs", bool(dummy))]}

    rec.probe("sec/no_secret_in_git_history",
              claim="No access key, secret key or private key was ever committed, in any "
                    "of the repository's commits.",
              request={"command": "git log -p --all", "scan": "the same patterns as the "
                        "bundle"},
              expected={"real_hits": []},
              pass_condition=["the history is scanned", "no real secret is found"],
              severity="critical", run=git_history)

    def npm_audit():
        npm = which("npm")
        web = ctx.repo / "web"
        if not npm:
            from ...harness.probe import Skip

            raise Skip("npm is not on PATH")
        if not (web / "node_modules").exists():
            from ...harness.probe import Skip

            raise Skip("web/node_modules is missing; npm ci has not run in this checkout")
        outcome = run_command([npm, "audit", "--json", "--audit-level=high"], cwd=web,
                              timeout=300)
        try:
            report = json.loads(outcome["stdout"] or "{}")
        except ValueError:
            report = {}
        vulnerabilities = ((report.get("metadata") or {}).get("vulnerabilities") or {})
        if not report:
            from ...harness.probe import Skip

            raise Skip("npm audit returned nothing usable (offline registry?): "
                       + (outcome["stderr"] or outcome["error"])[:160])
        return {"actual": {"vulnerabilities": vulnerabilities,
                           "exit": outcome["exit"], "seconds": outcome["seconds"]},
                "checks": [
                    check("no high or critical advisory in the dependency tree",
                          int(vulnerabilities.get("high") or 0) == 0
                          and int(vulnerabilities.get("critical") or 0) == 0,
                          vulnerabilities),
                ]}

    rec.probe("sec/npm_audit_clean",
              claim="The two frontend dependencies carry no known high or critical "
                    "advisory.",
              request={"command": "npm audit --json --audit-level=high", "cwd": "web"},
              expected={"high": 0, "critical": 0},
              pass_condition=["no high or critical advisory"],
              severity="high", run=npm_audit)

    def bucket_listing():
        from .common import http_json

        names = ["solar-clerk-demo", "solar-clerk-demo-8df6d4"]
        rows = {}
        for name in names:
            for region in ("ap-south-1", "ap-southeast-2"):
                url = "https://%s.s3.%s.amazonaws.com/?list-type=2" % (name, region)
                answer = http_json(url, timeout=10)
                body = answer.get("json")
                code = ""
                if isinstance(body, dict):
                    code = ((body.get("Error") or {}).get("Code")
                            or (body.get("error") or {}).get("code") or "")
                rows[name + "." + region] = {"status": answer["status"], "code": code,
                                             "error": answer["error"]}
        reachable = [key for key, row in rows.items() if row["status"] == 200]
        return {"actual": {"attempts": rows},
                "checks": [
                    check("the anonymous list attempt reached S3 (so the answer means "
                          "something)", any(row["status"] is not None
                                             for row in rows.values()), rows),
                    check("no bucket lists for an anonymous caller", reachable == [],
                          reachable),
                ]}

    rec.probe("sec/s3_bucket_not_listable",
              claim="An anonymous caller cannot list the bucket the demo writes to.",
              request={"urls": ["https://solar-clerk-demo.s3.ap-south-1.amazonaws.com/"
                                "?list-type=2", "https://solar-clerk-demo-8df6d4.s3."
                                "ap-southeast-2.amazonaws.com/?list-type=2"]},
              expected={"status": "404 or 403, never 200"},
              pass_condition=["no documented bucket name answers a list request"],
              severity="high", run=bucket_listing,
              note="The real bucket name is not in the repository, which is good and "
                   "also means this probe cannot prove the live bucket is private: it "
                   "can only prove the names a stranger can derive are not listable. "
                   "Proving the live bucket needs credentials, which this harness "
                   "does not have.")
