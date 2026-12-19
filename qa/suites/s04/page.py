"""Suite 4, part C: what the page says when the API fails.

A browser is suite 5. What can be checked here without one is the shipped page source:
the sentence it builds for an API error, the copy it holds for every refusal reason,
and the branch that decides whether a receipt was saved. These are source assertions,
and the probe ids say so.
"""

from __future__ import annotations

from pathlib import Path

from backend.contract import REFUSAL_REASONS

from .common import check, flaw

MAIN = Path("web") / "src" / "main.ts"
WHY = Path("web") / "src" / "view_input_why.ts"


def _read(ctx, relative):
    path = Path(ctx.repo) / relative
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def run(ctx, rec):
    main = _read(ctx, MAIN)
    why = _read(ctx, WHY)

    def error_sentence():
        window = ""
        start = main.find("function describeError")
        if start >= 0:
            window = main[start:start + 400]
        return {"actual": {"window": window}, "checks": [
            check("the page builds its error sentence from the API's code",
                  "${error.code}" in window, window[:160]),
            check("the page names the field when the API sends one",
                  "error.field" in window and "${field}" in window, window[:160]),
            check("the page shows the API's own message, not a replacement",
                  "${error.message}" in window, window[:160]),
        ]}
    rec.probe("page/error_shows_code_field_and_message", claim="The page renders a "
              "failed request as CODE (field): message from the API, so a reader can "
              "tell which call failed and why.",
              request={"scan": str(MAIN), "function": "describeError"},
              expected={"code": True, "field": True, "message": True},
              pass_condition=["all three parts come from the API's envelope"],
              severity="high", run=error_sentence)

    def refusal_copy():
        api = _read(ctx, Path("backend") / "api.py")
        missing = [reason for reason in REFUSAL_REASONS if reason not in why]
        return {"actual": {"missing": missing, "reasons": len(REFUSAL_REASONS)},
                "checks": [
                    check("every documented refusal reason has page copy",
                          missing == [], missing),
                ],
                "flaws": [flaw("the page carries copy for MANUAL_CHECK while no route "
                               "calls confirm_manual, so that branch cannot be reached",
                               "confirm_manual" not in api)]}
    rec.probe("page/every_refusal_reason_has_copy", claim="Every refusal reason the "
              "contract documents has a sentence on the page, so a refusal is never "
              "shown as a bare code.",
              request={"scan": str(WHY), "reasons": len(REFUSAL_REASONS)},
              expected={"missing": []},
              pass_condition=["no documented reason lacks copy"], severity="high",
              run=refusal_copy)

    def receipt_branch():
        start = main.find("async function saveReceipt")
        window = main[start:start + 1600] if start >= 0 else ""
        saved_at = window.find('status === "saved"')
        saved_text = window.find("Receipt saved for")
        disabled_at = window.find('status === "disabled"')
        failed_text = window.find("could not be stored")
        ordered = (-1 not in (saved_at, saved_text, disabled_at, failed_text)
                   and saved_at < saved_text < disabled_at < failed_text)
        return {"actual": {"saved_branch": saved_at, "saved_text": saved_text,
                           "disabled_branch": disabled_at, "failed_text": failed_text},
                "checks": [
                    check("the page says a receipt was saved only inside the saved "
                          "branch", ordered, ordered),
                    check("a disabled store gets its own sentence",
                          "switched off" in window, "switched off" in window),
                    check("an unavailable store says the receipt was not stored and "
                          "the run is unaffected", "unaffected" in window,
                          "unaffected" in window),
                ]}
    rec.probe("page/receipt_never_claims_saved_on_failure", claim="The page claims a "
              "receipt only when the API said saved; a disabled or unavailable store "
              "gets a sentence that says no receipt was written.",
              request={"scan": str(MAIN), "function": "saveReceipt"},
              expected={"saved copy only in the saved branch": True},
              pass_condition=["the branches are ordered and distinct"],
              severity="critical", run=receipt_branch)

    def offline_banner():
        window = ""
        start = main.find("function showOffline")
        if start >= 0:
            window = main[start:start + 900]
        return {"actual": {"window": window[:400]}, "checks": [
            check("the offline banner says the API could not be reached",
                  "could not be reached" in window, "could not be reached" in window),
            check("it says the result shown is not a live run",
                  "not a live run" in window, "not a live run" in window),
            check("it says the numbers are real engine output, not a substitute",
                  "real engine output" in window, "real engine output" in window),
        ]}
    rec.probe("page/offline_banner_is_not_a_success_claim", claim="When the API cannot "
              "be reached the page says so and labels what it is showing, instead of "
              "presenting the saved replay as a live answer.",
              request={"scan": str(MAIN), "function": "showOffline"},
              expected={"copy": ["could not be reached", "not a live run"]},
              pass_condition=["the banner names the failure and the label"],
              severity="high", run=offline_banner)
