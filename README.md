# ArbForge paper ledger

Written by the scheduled cloud run (`scripts/arbforge_cloud_tick.sh` on the
`arbforge` branch). `ledger.sql` is the whole SQLite paper ledger as SQL
text; `reports/` holds the daily reports. Paper trading only: nothing here
was ever placed. Restore locally with
`uv run python -m soccer_quant.arbforge restore --file ledger.sql`.
