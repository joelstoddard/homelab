"""Settings that depend on the role, and the Authelia login."""
from os import environ

# Anything but primary is read-only, a missing value included.
MAINTENANCE_MODE = environ.get("NETBOX_ROLE") != "primary"
BANNER_MAINTENANCE = "Read-only mirror of NetBox Cloud, replaced every night."

REMOTE_AUTH_ENABLED = True
REMOTE_AUTH_BACKEND = "social_core.backends.open_id_connect.OpenIdConnectAuth"
SOCIAL_AUTH_OIDC_OIDC_ENDPOINT = environ["OIDC_ISSUER"]
SOCIAL_AUTH_OIDC_KEY = "netbox"
SOCIAL_AUTH_OIDC_SECRET = environ["OIDC_CLIENT_SECRET"]
# prepare.py links the one account by this name; Authelia's sub is opaque.
SOCIAL_AUTH_OIDC_ID_KEY = "preferred_username"
# NetBox's default without the steps that create or link accounts, so a login
# that prepare.py did not link is refused.
SOCIAL_AUTH_PIPELINE = (
    "social_core.pipeline.social_auth.social_details",
    "social_core.pipeline.social_auth.social_uid",
    "social_core.pipeline.social_auth.auth_allowed",
    "social_core.pipeline.social_auth.social_user",
    "social_core.pipeline.social_auth.load_extra_data",
)
