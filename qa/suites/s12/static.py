"""What the judge's link serves, before any browser is involved.

A judge who clicks the link either gets a page or does not, and the page either carries
the right build or does not. These four probes answer that over plain HTTP: the page,
its bundle and stylesheet, the two recorded-extraction fixtures, and whether the bundle
is pointed at the same API this suite's sibling (suite 11) is testing. They run even on
a machine with no browser, which is why they are separate from the browser flow.
"""

from __future__ import annotations

import http.client
import json
import re
import ssl
from urllib.parse import urlsplit

from .helpers import check, flaw, one_line

DEFAULT_PAGE = "https://anjney-lawaniya.github.io/Solar_Clerk/"
PAGE_URL = __import__("os").environ.get("SOLAR_QA_PAGE") or DEFAULT_PAGE
DEFAULT_API = "https://pixolm0ztg.execute-api.ap-southeast-2.amazonaws.com"
API_BASE = (__import__("os").environ.get("SOLAR_QA_API") or DEFAULT_API).rstrip("/")


def get(url: str, timeout: float = 30.0) -> dict:
    """One GET, no proxy, no redirects. Redirects are recorded, not followed."""
    parts = urlsplit(url)
    answer = {"url": url, "status": None, "headers": {}, "body": b"", "error": ""}
    connection = None
    try:
        context = ssl.create_default_context() if parts.scheme == "https" else None
        connection = (http.client.HTTPSConnection(parts.hostname, parts.port or 443,
                                                  timeout=timeout, context=context)
                      if parts.scheme == "https"
                      else http.client.HTTPConnection(parts.hostname, parts.port or 80,
                                                      timeout=timeout))
        connection.request("GET", parts.path or "/", headers={"Accept": "*/*"})
        response = connection.getresponse()
        answer["status"] = int(response.status)
        answer["headers"] = {name.lower(): value for name, value in response.getheaders()}
        answer["body"] = response.read()
    except Exception as error:
        answer["error"] = type(error).__name__ + ": " + str(error)[:200]
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
    return answer


def post_json(url: str, payload, timeout: float = 45.0) -> dict:
    """One POST, no proxy, no redirects, the body as JSON."""
    parts = urlsplit(url)
    answer = {"url": url, "status": None, "headers": {}, "json": None, "error": ""}
    connection = None
    try:
        context = ssl.create_default_context() if parts.scheme == "https" else None
        connection = (http.client.HTTPSConnection(parts.hostname, parts.port or 443,
                                                  timeout=timeout, context=context)
                      if parts.scheme == "https"
                      else http.client.HTTPConnection(parts.hostname, parts.port or 80,
                                                      timeout=timeout))
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        connection.request("POST", parts.path or "/", body=body,
                           headers={"Content-Type": "application/json",
                                    "Accept": "application/json"})
        response = connection.getresponse()
        answer["status"] = int(response.status)
        answer["headers"] = {name.lower(): value for name, value in response.getheaders()}
        text = response.read().decode("utf-8", "replace")
        answer["json"] = json.loads(text) if text else None
    except Exception as error:
        answer["error"] = type(error).__name__ + ": " + str(error)[:200]
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
    return answer


def run(ctx, rec):
    page = get(PAGE_URL)
    index = page["body"].decode("utf-8", "replace") if page["body"] else ""
    scripts = re.findall(r'src="([^"]+\.js)"', index)
    styles = re.findall(r'href="([^"]+\.css)"', index)
    base = PAGE_URL if PAGE_URL.endswith("/") else PAGE_URL + "/"

    def page_served():
        if page["error"]:
            return {"actual": {"error": page["error"]},
                    "checks": [check("the judge link answers", False, page["error"])]}
        checks = [
            check("the page answers 200", page["status"] == 200, page["status"]),
            check("it is HTML", "text/html" in page["headers"].get("content-type", ""),
                  page["headers"].get("content-type")),
            check("it is the Solar Clerk page", "<title>Solar Clerk</title>" in index,
                  one_line(index[:80])),
            check("the anchor the skip link points at exists", 'id="start"' in index,
                  'id="start"' in index),
            check("the page loads a module bundle", bool(scripts), scripts),
            check("the page loads a stylesheet", bool(styles), styles),
        ]
        return {"actual": {"status": page["status"], "scripts": scripts, "styles": styles,
                           "bytes": len(page["body"])}, "checks": checks}

    rec.probe("s12/page_served",
              claim="The judge link serves the built Solar Clerk page: HTML, a module bundle, "
                    "a stylesheet and the #start anchor the skip link names.",
              request={"method": "GET", "url": PAGE_URL},
              expected={"status": 200, "content_type": "text/html",
                        "contains": ["<title>Solar Clerk</title>", 'id="start"']},
              pass_condition=["200 HTML", "the title is Solar Clerk", "#start exists",
                              "a bundle and a stylesheet are referenced"],
              severity="critical", run=page_served)

    bundle_url = base + scripts[0].lstrip("./") if scripts else None
    style_url = base + styles[0].lstrip("./") if styles else None
    bundle = get(bundle_url) if bundle_url else {"status": None, "body": b"", "headers": {},
                                                 "error": "no bundle in the page"}
    style = get(style_url) if style_url else {"status": None, "body": b"", "headers": {},
                                              "error": "no stylesheet in the page"}
    bundle_text = bundle["body"].decode("utf-8", "replace") if bundle["body"] else ""

    def assets_served():
        checks = [
            check("the bundle answers 200", bundle.get("status") == 200, bundle.get("status")),
            check("the bundle is a real script, not an error page",
                  len(bundle["body"]) > 20000 and "function" in bundle_text[:4000],
                  {"bytes": len(bundle["body"])}),
            check("the stylesheet answers 200", style.get("status") == 200, style.get("status")),
            check("the stylesheet is not empty", len(style["body"]) > 1000,
                  {"bytes": len(style["body"])}),
        ]
        return {"actual": {"bundle": bundle_url, "bundle_bytes": len(bundle["body"]),
                           "style": style_url, "style_bytes": len(style["body"])},
                "checks": checks}

    rec.probe("s12/assets_served",
              claim="The bundle and the stylesheet the page references are both served and are "
                    "real files, not a Pages 404 page.",
              request={"method": "GET", "urls": [bundle_url, style_url]},
              expected={"bundle": 200, "style": 200},
              pass_condition=["both answer 200", "the bundle is over 20 KB of script",
                              "the stylesheet is over 1 KB"],
              severity="critical", run=assets_served)

    def bundle_points_at_the_deployment():
        calls_api = API_BASE.replace("https://", "") in bundle_text
        recorded = "lab/sample.csv" in bundle_text and "lab/image-table-ok.png" in bundle_text
        checks = [
            check("the bundle names the API host this suite tests", calls_api,
                  {"looking_for": API_BASE.replace("https://", ""), "found": calls_api}),
            check("the bundle names the recorded extraction fixtures", recorded, recorded),
        ]
        return {"actual": {"api_host_in_bundle": calls_api, "fixtures_in_bundle": recorded},
                "checks": checks,
                "flaws": [flaw("the bundle does not call %s, so the deployed page and the "
                               "deployed API this suite checks are not the same pair"
                               % API_BASE, not calls_api)]}

    rec.probe("s12/bundle_points_at_the_deployment",
              claim="The deployed page is built against the deployed API, so suite 11's "
                    "findings about that endpoint are findings about this page.",
              request={"bundle": bundle_url, "expects": API_BASE},
              expected={"api_host_in_bundle": True, "recorded_fixtures_in_bundle": True},
              pass_condition=["the bundle names the API host", "the fixtures are named"],
              severity="high", run=bundle_points_at_the_deployment)

    csv = get(base + "lab/sample.csv")
    image = get(base + "lab/image-table-ok.png")
    csv_text = csv["body"].decode("utf-8", "replace") if csv["body"] else ""
    rows = [line for line in csv_text.splitlines() if line.strip()
            and not line.lower().startswith(("date", "day"))]

    def fixtures_served():
        checks = [
            check("the recorded CSV answers 200", csv.get("status") == 200, csv.get("status")),
            check("the recorded CSV has rows", len(rows) >= 2, len(rows)),
            check("the recorded image answers 200", image.get("status") == 200,
                  image.get("status")),
            check("the recorded image is a PNG",
                  image["body"][:8] == b"\x89PNG\r\n\x1a\n",
                  image["body"][:8].hex()),
            check("the recorded image is a real image", len(image["body"]) > 2000,
                  {"bytes": len(image["body"])}),
        ]
        return {"actual": {"csv_rows": len(rows), "csv_head": one_line(csv_text[:160]),
                           "image_bytes": len(image["body"]),
                           "image_type": image["headers"].get("content-type")},
                "checks": checks}

    rec.probe("s12/recorded_fixtures_served",
              claim="The recorded extraction the judge is asked to click is really served: the "
                    "CSV with rows and the PNG beside it.",
              request={"method": "GET", "urls": [base + "lab/sample.csv",
                                                 base + "lab/image-table-ok.png"]},
              expected={"csv_status": 200, "csv_rows": ">= 2", "png_magic": True},
              pass_condition=["both answer 200", "the CSV has rows",
                              "the image starts with the PNG signature"],
              severity="high", run=fixtures_served)
