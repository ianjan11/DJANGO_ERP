"""Runtime tenancy: tenant context, lookup, connections, middleware, router.

Kept free of imports on purpose: the router is loaded lazily by Django and
must not trigger model imports. Import from the submodules directly.
"""
