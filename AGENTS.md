# Records agent notes

## Which copy you're in

Edit code only in a Git dev checkout: `~/projects/Records` on the Mac or on `rpiserver`. GitHub `main` is the source of truth; `git pull` on `main` before branching, since work also happens on the other machine.

On `rpiserver`, `~/records` is the live deploy target that `records.service` runs from. It is rsync'd output, not a repo, and every deploy overwrites it. Treat it and `/var/lib/records` (production DB and uploads) as read-only.

## Running and deploying on rpiserver

- Dev server: port 8001, started from the checkout root with no `RECORDS_*` env vars, so its data stays in the checkout's gitignored `records.db` and `uploads/`. Production owns port 8000.
- Deploy: `./deploy/deploy_pi.sh`, only when the owner asks, from a clean, up-to-date `main`.

Commands and rationale: README, "rpiserver deployment" → "Where development happens".
