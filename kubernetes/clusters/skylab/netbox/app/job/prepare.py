"""Turn a restored Cloud database into the mirror's: docs/design/netbox-mirror.md, "Nightly job"."""
import os
import sys

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "netbox.settings")
django.setup()

from django.apps import apps
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from social_django.models import UserSocialAuth

from core.models import ObjectType
from dcim.models import Device, DeviceType
from extras.models import ImageAttachment, ScriptModule
from ipam.models import IPAddress
from users.constants import OBJECTPERMISSION_OBJECT_TYPES
from users.models import ObjectPermission, Token, User
from virtualization.models import VirtualMachine


def refuse_a_newer_schema():
    """Cloud can run a newer plugin at the same NetBox version."""
    loader = MigrationLoader(connection)
    known = set(loader.disk_migrations)
    known.update(old for migration in loader.disk_migrations.values() for old in migration.replaces)
    installed = {app.label for app in apps.get_app_configs()}
    unknown = sorted(".".join(key) for key in loader.applied_migrations if key[0] in installed and key not in known)
    if unknown:
        sys.exit(f"NetBox Cloud is newer than this image or its plugins: {', '.join(unknown)}")


def replace_logins(env):
    """No login that Cloud knows works here, and the mirror's own come back every night."""
    Token.objects.all().delete()
    UserSocialAuth.objects.all().delete()
    Session.objects.all().delete()
    for user in User.objects.all():
        user.set_unusable_password()
        user.save()

    superuser = {"is_superuser": True, "is_active": True}
    admin, _ = User.objects.update_or_create(username=env["ADMIN_USERNAME"], defaults=superuser)
    UserSocialAuth.objects.create(user=admin, provider="oidc", uid=env["ADMIN_USERNAME"])
    breakglass, _ = User.objects.update_or_create(username="breakglass", defaults=superuser)
    breakglass.set_password(env["BREAKGLASS_PASSWORD"])
    breakglass.save()

    automation, _ = User.objects.update_or_create(
        username="automation", defaults={"is_superuser": False, "is_active": True})
    view, _ = ObjectPermission.objects.update_or_create(
        name="mirror: automation", defaults={"actions": ["view"], "enabled": True})
    installed = [app.label for app in apps.get_app_configs() if app.label != "users"]
    view.object_types.set(ObjectType.objects.filter(OBJECTPERMISSION_OBJECT_TYPES, app_label__in=installed))
    view.users.set([automation])
    token = Token(user=automation, version=2, write_enabled=False,
                  key=env["API_TOKEN_KEY"], token=env["API_TOKEN_SECRET"])
    token.save()
    if not Token.objects.get(key=env["API_TOKEN_KEY"]).validate(env["API_TOKEN_SECRET"]):
        sys.exit("the API token does not validate")


def refuse_an_empty_database():
    counts = {model.__name__: model.objects.count() for model in (Device, IPAddress, VirtualMachine)}
    print(counts)
    if not all(counts.values()):
        sys.exit("the restored database is missing data")


def warn_about_files():
    """The backup is the database alone, so any uploaded file is missing here."""
    files = (ImageAttachment.objects.count() + ScriptModule.objects.count()
             + DeviceType.objects.exclude(front_image="", rear_image="").count())
    if files:
        print(f"warning: {files} records name uploaded files that the backup does not hold")


def main(env):
    if env.get("NETBOX_ROLE") == "primary":
        print("primary: nothing to prepare")
        return
    if connection.settings_dict["NAME"] != "netbox_next":
        sys.exit("refusing to prepare any database but netbox_next")
    refuse_a_newer_schema()
    call_command("migrate", interactive=False, verbosity=0)
    refuse_an_empty_database()
    replace_logins(env)
    warn_about_files()


main(os.environ)
