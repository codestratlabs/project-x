"""One module per dataset kind. A new kind: add a module with run(source, dataset, ident, ctx) -> list[dict] and register
it here; a new source of an existing kind needs only an entry in sources.json."""
from . import bulk_table, rest_search

KINDS = {"bulk_table": bulk_table.run, "rest_search": rest_search.run}
