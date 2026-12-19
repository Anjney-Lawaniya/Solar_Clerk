# Suite 6: time and calendar

The page is driven through the same browser rig as suite 5, with the result's clock
moved to a date that breaks naive code.

Cases: an outage window crossing midnight, a month end, a year end and a leap day;
a run recorded at 23:59 read at 23:59 and at 00:01 the next morning; a leap day as
the run's own date; a date that does not exist (29 Feb 2023); the exact edge of the
72-hour horizon; the same instant written with a Z offset, a +05:30 offset and no
offset; the chart's midnight labels measured for overlap at three start hours; three
frozen browser clocks rendering the same body; and ledger rows dated 31 December,
29 February and 1 March.

Expected strings are computed from the input in `clocks.py`, not read back from the
page. Month names are spelled out so a machine locale cannot change the expectation.

Not covered: the planner's own date arithmetic (suite 2), and a live transition of
the backend's clock across midnight.
