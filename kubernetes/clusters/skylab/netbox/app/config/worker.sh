# Branches merge in a background job; a mirror runs none.
if [ "$NETBOX_ROLE" = primary ]; then
  exec python manage.py rqworker
fi
exec sleep infinity
