# Routine recovery

If a domain command conflicts, inspect the current version and the failed command's response before retrying. Reuse the same idempotency key only for an identical request. Do not rerun a historical publication with a different payload and the same key.

A failed `lookup.renew` rolls back together with its claim on the prior lookup, so the same continuation can be retried without leaving an in-progress marker. Re-issuing a packet with the same packet reference after a lost receipt returns the original packet instead of creating a second one; if that original packet is already stale, the retry reports the status only.

If a background health check fails, inspect the service logs and available volume space. Keep the last known good snapshot before restarting the storage process. Compose removal without the volume flag preserves SQLite state between runs.
