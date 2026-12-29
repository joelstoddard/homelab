"""The plugins, and the database settings that Branching requires."""
from os import environ

from netbox_branching.utilities import DynamicSchemaDict

PLUGINS = ["netbox_diode_plugin", "netbox_branching"]

# Replaces configuration.py's DATABASES whole. The nightly swap ends live
# connections; CONN_HEALTH_CHECKS reconnects instead of failing a request.
DATABASES = DynamicSchemaDict({
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": environ["DB_NAME"],
        "USER": environ["DB_USER"],
        "PASSWORD": environ["DB_PASSWORD"],
        "HOST": environ["DB_HOST"],
        "PORT": "",
        "CONN_MAX_AGE": 300,
        "CONN_HEALTH_CHECKS": True,
    }
})
DATABASE_ROUTERS = ["netbox_branching.database.BranchAwareRouter"]
