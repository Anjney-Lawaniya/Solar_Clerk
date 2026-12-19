"""Fixture builders for suite 6: results whose clock is somewhere awkward.

Every timestamp the page prints is derived from the wire, so a time case is a body
with the timestamps moved and the values kept. The builders here take an aware
datetime in IST and write the RFC 3339 form the contract uses, then compute the
string the page should print, so a probe's expected value is written next to the
input instead of being read back from the page.

Month and day names are spelled out rather than formatted with strftime, because
strftime follows the machine's locale and a QA run must not depend on that.
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def ist(*parts) -> datetime:
    return datetime(*parts, tzinfo=IST)


def iso(moment: datetime) -> str:
    """RFC 3339 with the +05:30 offset, the form the contract uses."""
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + "+05:30"


def day_label(moment: datetime) -> str:
    return "%02d %s %04d" % (moment.day, MONTHS[moment.month - 1], moment.year)


def short_day(moment: datetime) -> str:
    return "%02d %s" % (moment.day, MONTHS[moment.month - 1])


def clock_label(moment: datetime) -> str:
    return moment.strftime("%H:%M") + " IST"


def day_clock(moment: datetime) -> str:
    return day_label(moment) + ", " + clock_label(moment)


def retime(baseline: dict, *, as_of: datetime, outage_from: datetime,
           outage_until: datetime, forecast_start: datetime,
           history_dates=None, wash_at=None, shift_start=None,
           reserve_cross_at=None) -> dict:
    """The baseline result with its clock moved and nothing else changed.

    `forecast_start` is the right edge of the first forecast interval; the other 71
    rows follow it one hour apart, exactly as the wire carries them.
    """
    body = copy.deepcopy(baseline)
    body["as_of"] = iso(as_of)
    body["source"]["clock"] = iso(as_of)

    backup = body.get("backup")
    if backup is not None:
        backup["from"] = iso(outage_from)
        backup["until"] = iso(outage_until)
        backup["reserve_cross_at"] = (None if reserve_cross_at is None
                                      else iso(reserve_cross_at))

    forecast = body.get("forecast")
    if forecast:
        for index, row in enumerate(forecast):
            row["end"] = iso(forecast_start + timedelta(hours=index))

    if history_dates is not None:
        for row, moment in zip(body.get("history_days") or [], history_dates):
            row["date"] = moment.strftime("%Y-%m-%d")

    wash = body.get("wash")
    if wash is not None and wash_at is not None:
        wash["wash_at"] = iso(wash_at)

    shift = body.get("shift")
    if shift is not None and shift_start is not None:
        shift["start"] = iso(shift_start)
        shift["end"] = iso(shift_start + timedelta(hours=1))
    return body
