# resources/cloudflare/

Declares skylab's Cloudflare Tunnel, its ingress routes, the token
cloudflared runs with, and one proxied DNS record per public hostname. The
design is in `docs/design/skylab-ingress.md`; the order of the steps is in
`docs/skylab-cutover.md`.

No gate: the tunnel is free and sits idle until cloudflared connects, so the
default `make -C opentofu` loop runs this directory. The DNS-only `turn`
record is in `../skylab/`, because it points at skylab's primary IP and
exists only while skylab does.

## Hostnames

`hostnames.tf` lists every name: a route to its in-cluster Service and a
proxied CNAME to the tunnel each: the apex, `www` and `metachat`.

## Forgejo's ACME challenge

`acme.tf` holds one DNS-only record: `_acme-challenge.forgejo.<LAN domain>`,
a permanent CNAME to the same name in the challenge zone. It has no tunnel
route (`docs/design/skylab-forgejo.md`, "Name and certificate").

## Before the first run

1. Create an API token with Account › Cloudflare Tunnel › Edit and
   Zone › DNS › Edit, on the two app zones and the LAN domain's zone. The
   token needs no access to the challenge zone: only skylab's cert-manager
   writes there, with its own token.
2. Create `secrets.env` here, SOPS-encrypted:

   ```bash
   sops opentofu/resources/cloudflare/secrets.env
   ```

   | Line | Holds |
   |---|---|
   | `CLOUDFLARE_API_TOKEN` | The token from step 1; the provider reads it natively |
   | `TF_VAR_account_id` | The account ID that owns the tunnel |
   | `TF_VAR_joelst_zone`, `TF_VAR_joelst_zone_id` | joelst's zone (`example.com`) and its zone ID |
   | `TF_VAR_metachat_zone`, `TF_VAR_metachat_zone_id` | metachat's zone (`example.net`) and its zone ID |
   | `TF_VAR_lan_zone`, `TF_VAR_lan_zone_id` | The LAN domain's zone and its zone ID |
   | `TF_VAR_acme_zone` | The name of the zone that holds Forgejo's ACME challenge (`example.org`) |

   The Makefile refuses every run that includes this directory until the
   file exists, because the provider does not configure without a token.

## Running it

```bash
make -C opentofu check LIMIT=cloudflare
make -C opentofu apply LIMIT=cloudflare
```

A planned change to a record's `type`, `content`, `proxied` or `ttl` means a
variable is wrong: stop.

## The tunnel token

Once, after the first apply, from the repo root on the branch that adds the
`cloudflared` layer:

```bash
set -o pipefail
export TF_ENCRYPTION="$(opentofu/scripts/build-tf-encryption.sh)"
tofu -chdir=opentofu/resources/cloudflare init -input=false
tofu -chdir=opentofu/resources/cloudflare output -raw tunnel_token \
  | python3 -c 'import json, sys; print(json.dumps({"apiVersion": "v1", "kind": "Secret",
      "metadata": {"name": "cloudflared-token", "namespace": "cloudflared"},
      "stringData": {"token": sys.stdin.read()}}))' \
  | sops encrypt --filename-override kubernetes/clusters/skylab/cloudflared/app/secret.sops.yaml \
      --input-type json --output-type yaml /dev/stdin \
  > secret.sops.yaml.tmp \
  && mv secret.sops.yaml.tmp kubernetes/clusters/skylab/cloudflared/app/secret.sops.yaml
```

A failed `tofu` still lets the later stages encrypt an empty token, so the
output lands in a temporary file that `pipefail` and `&&` move into place only
when every stage succeeded. The Secret is `cloudflared-token`, key `token`, which cloudflared reads with
`--token-file`. Nothing prints the value. Repeat it only after refreshing the
token.
