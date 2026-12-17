# BigD Monitor on Fleet

Use this only for the BigD Monitor repository with the `monitor` profile. Confirm the project from `fleet context` and its Git origin. A generic Sail, Laravel or PHP project can have a different setup.

## Before the first database-backed test or benchmark

Pick the database first. For MySQL or Redis work, switch the new task with `fleet infra "$(fleet here)"`. Fleet prepares only the initial user, company and site. Tank and flow meter factories require the units catalog. Report tests also require registered handlers.

On a **fresh** Fleet database, load the catalogs once through Sail before making fixtures. Run from the host in the same T3 thread.

```sh
fleet exec -- bash -euc '
  grep -qx APP_ENV=local .env
  grep -qx COMPOSE_PROJECT_NAME=fleetmonitor .env
  test ! -e bootstrap/cache/config.php
  if grep -qx DB_CONNECTION=sqlite .env; then
    grep -qx DB_DATABASE=/var/www/html/database/database.sqlite .env
  else
    grep -qx DB_CONNECTION=mysql .env
    grep -qx DB_HOST=mysql .env
    grep -qx DB_DATABASE=fleet .env
  fi
  ./vendor/bin/sail artisan db:seed --class=UnitSeeder --no-interaction
  ./vendor/bin/sail artisan db:seed --class=ReportHandlerSeeder --no-interaction
'
```

SQLite and MySQL are independent. Repeat on switching to a newly created MySQL database. For ticket workflows also load `TicketSpecificationTypeSeeder` if needed. Keep CI's intentionally empty in-memory unit test profile intact.

On resume, preserve existing test data. If setup is uncertain, check the active database first. Load only the missing catalogs on an isolated development database. Never reset, reseed an entire existing database, change application assertions to compensate for missing fixtures, or test seeders themselves.

## Delivery

Follow the pinned project’s issue and PR rules, evidence requirements and verification steps. Keep the issue prefix, closing line, template and review requirements when publishing a saved branch. Check static analysis against affected paths before pushing. A clean shared checkout is not evidence of a clean remote diff. Inspect `fleet status` after saving and review `fleet diff --base` before publishing.

Fleet saves a branch without checking it out. The checkout-based creation script reads the host’s current branch. Never run it against the shared checkout as a stand-in for a saved branch. When the authorized delivery workflow allows Fleet, use `fleet pr --issue GH-123 --base master --title "Description" --body-file /path/to/reviewed.md` with the actual verified issue and completed template. Add `--dry-run` for local validation. If the host PR tool requires a checkout, check GitHub for an existing PR before retrying through an allowed path. Link the returned URL to T3 immediately and verify the published body, head and base.
