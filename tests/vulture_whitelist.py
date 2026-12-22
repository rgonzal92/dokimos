"""Vulture whitelist: names vulture reports that are used in ways it cannot see.

Only false positives belong here: delete real dead code. New entries need approval (scripts/budget-guard).
When a name moves, change its path here. When vulture stops reporting it, delete its line (test_no_dead_code).
msgspec fields, sqlite3 row_factory, the GraphQL visitor and signal handler arguments are false positives.
"""

_.enter_fragment_spread  # unused method (lib/dokimos/codemap/graphql.py)
editable  # unused variable (lib/dokimos/core/models.py)
min_present  # unused variable (lib/dokimos/core/models.py)
max_present  # unused variable (lib/dokimos/core/models.py)
aria_invalid  # unused variable (lib/dokimos/core/models.py)
group_start  # unused variable (lib/dokimos/core/models.py)
group_end  # unused variable (lib/dokimos/core/models.py)
healed_locators  # unused variable (lib/dokimos/core/models.py)
eval_results  # unused variable (lib/dokimos/core/models.py)
prior_activity  # unused variable (lib/dokimos/core/models.py)
history_refreshed  # unused variable (lib/dokimos/store/codemap_store/_batch.py)
skipped_unbound  # unused variable (lib/dokimos/store/codemap_store/_batch.py)
_.row_factory  # unused attribute (lib/dokimos/store/codemap_store/_lookup.py)
_.row_factory  # unused attribute (lib/dokimos/codemap/trace/_search.py)
_.row_factory  # unused attribute (lib/dokimos/store/codemap_store/_impact_match.py)
_.row_factory  # unused attribute (lib/dokimos/store/db.py)
_.row_factory  # unused attribute (lib/dokimos/store/db.py)
signum  # unused variable (lib/dokimos/surface/pdf_check.py)
