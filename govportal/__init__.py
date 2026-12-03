"""Government-portal connector: searches every website of the master list for one company and saves what it finds.

Isolated from the main pipeline: the pipeline never imports this package; run_company.py only starts
`python -m govportal run <company> --from-pipeline`, which does nothing while the switch is off (settings.json
"enabled", env PX_GOV_PORTALS). See README.md.
"""
