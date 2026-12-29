# Install the pinned plugins to the Volume, once per pin set, so that a restart
# needs no PyPI: docs/design/netbox-mirror.md, "Plugins".
set -eu
python=/opt/netbox/venv/bin/python
key=$( (cat /config/requirements.txt /config/build-requirements.txt; "$python" -V) | sha256sum | cut -c1-16)
if [ ! -d "/plugins/$key" ]; then
  rm -rf /plugins/tmp
  # Diode is published as source only; the constraints pin its build tools.
  uv pip install --require-hashes --build-constraints /config/build-requirements.txt \
    --only-binary :all: --no-binary netboxlabs-diode-netbox-plugin \
    --python "$python" --target /plugins/tmp -r /config/requirements.txt
  mv /plugins/tmp "/plugins/$key"
fi
ln -sfn "$key" /plugins/current
for old in /plugins/*; do
  case "$old" in "/plugins/$key" | /plugins/current) ;; *) rm -rf "$old" ;; esac
done
