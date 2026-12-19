# The payload cap: why it is not in the deploy script

`scripts/deploy_live_aws.py` now sets route-level throttling on the `$default` stage
(`THROTTLE_RATE_LIMIT = 8.0`, `THROTTLE_BURST_LIMIT = 16`). That closes the open-tap
half of the bill.

The payload half cannot be closed from the deploy script. The API is an HTTP API
(protocol 2.0 payload format, `$default` route), and API Gateway HTTP APIs have a fixed
10 MB request limit with no stage, route or integration setting to change it. The 10 MB
refusal therefore always comes from the gateway, before the Lambda runs, with
`{"message":"Request Entity Too Large"}`, no CORS header and no v1 envelope. Probe
`s11/envelope_gateway_413` measures exactly that.

The only place a smaller cap can live is the handler, so that anything between the
app's own limit and the gateway's 10 MB is refused with the v1 envelope and CORS. That
is a change to `backend/api.py`, which this stream does not ship: another stream has
edited that file for the LIMIT/429 work, and a stale copy from this checkout would
revert it. Apply this patch to the merged `backend/api.py` instead:

```python
# near the other module constants
MAX_BODY_BYTES = 2 * 1024 * 1024   # above a 1 MiB image once base64, below the gateway's 10 MB
```

```python
def _body_json(body) -> dict:
    if body is None or (isinstance(body, str) and not body.strip()):
        raise ApiError("BAD_REQUEST", "Expected a JSON body.", "body")
    # The gateway refuses anything over 10 MB before this code runs, and that refusal
    # carries neither CORS nor the v1 envelope. Everything below that ceiling is refused
    # here instead, in the envelope the browser knows how to read.
    if isinstance(body, (str, bytes, bytearray)) and len(body) > MAX_BODY_BYTES:
        raise ApiError("TOO_LARGE", "Request body must be 2 MiB or less.", "body")
    ...
```

`TOO_LARGE` already maps to 413 in `STATUS_BY_CODE`, so the response is the documented
envelope with CORS on it. 2 MiB is chosen because the import route's own ceiling is a
1 MiB image, which is about 1.4 MB once base64-encoded: the cap sits above every
legitimate request and well below the gateway's.

After that patch, `s11/envelope_gateway_413` changes meaning: a body between 2 MiB and
10 MB passes with the envelope, and a body over 10 MB still fails, because that one is
the gateway's and no application code can reach it. The probe's expected values should
then be split in two, which is what this note is here to make possible.
