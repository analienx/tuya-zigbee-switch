# Independent ZG-204ZL OTA batches

Use a private site profile with `"parallel_ota_policy": "independent"` and
`"parallel_ota_max": 0` (or omit the capacity). There is no configured
target count ceiling. A positive integer >=3 optionally bounds the worker
pool and shared admission. Each target retains its own exact IEEE, sealed
image hash, transaction, lease, retry journal and live boot verification.
New transfers pace at admission according to the active owner count,
at least 1800 ms and at most 10000 ms per response, or a slower configured
delay within that range. Existing transfers are not retuned. Unknown
transports retain their device-specific lease; conclusively stopped
transports do not consume airtime capacity but still prohibit duplicate
writes until reconciled. Legacy explicit contracts remain unchanged.
No firmware or converter bytes change.
