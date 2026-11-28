# SOPS recipients: one key per holder

Every SOPS file in this public repo is encrypted to a list of age keys, one
per holder, so a lost device is cut off by re-keying, without touching the
others. `.sops.yaml` names each public key once in its `recipients:` block;
each rule lists names.

| Name | Holder | Rules |
|---|---|---|
| `mac` | The Mac, `~/.config/sops/age/keys.txt` | all |
| `operator` | The operator Pi, `~/.config/sops/age/keys.txt` | all |
| `recovery` | Bitwarden item `homelab sops recovery` only, never on a device | all |
| `homelab` | The home cluster's `sops-age` Secret; Bitwarden item `homelab sops cluster` | `kubernetes/` except skylab |
| `skylab` | Skylab's `sops-age` Secret; Bitwarden item `skylab sops cluster` | skylab only |

A cluster key decrypts only its own tree, so a compromised cluster reads
none of the Ansible, OpenTofu or scripts secrets. The recovery key exists so
that losing every device is not fatal: Bitwarden (bitwarden.eu) is reachable
from any browser with the master password.

## Why the rules look like this

- **A flat `age: [*name, ...]` list.** YAML cannot merge two aliased lists,
  and several `key_groups` mean "a key from every group" (Shamir), not "any
  key". sops 3.12.2 accepts the extra top-level `recipients:` key.
- **`make lint-sops` checks recipients.** `scripts/sops-recipients` compares
  each covered file's recipient list (plain text in its `sops` metadata)
  with its first-matching rule, so a forgotten re-key fails CI without a key.
  It reads only the `.sops.yaml` shape above and exits 2 on anything else;
  CI runs it before any venv exists, so it uses no YAML library.
- **Retiring a key also rotates.** `sops updatekeys` re-wraps each file's
  existing data key for the new list and keeps the data key itself. A retired
  key that unwraps that data key from an old commit then reads every value
  written later. `sops rotate` gives each file a new data key, which stops it.

## Limits

- **History cannot be revoked.** A key decrypts every version committed
  while it was a recipient, for as long as git history exists. Retiring a
  key protects only values written after the rotation. After a key is
  actually lost, change the secret values themselves (tokens, passwords,
  the OpenTofu state passphrase).
- **CI cannot prove a rotation ran.** It holds no key; the drift check sees
  recipients, not data keys.
- **Only the checkout re-keys.** The targets and the drift check see files
  in the checkout they run in. Unmerged branches keep their old recipients
  until rebased onto the re-keyed `main`.

## Runbook

Every step runs from the repo root on a device whose key is still a
recipient (`SOPS_AGE_KEY_FILE` pointing at it). A private key never leaves
its device or Bitwarden; only `age1…` public keys go into `.sops.yaml`.

### Add a device

1. On the device: `age-keygen -o ~/.config/sops/age/keys.txt` and
   `chmod 600` it. `age-keygen -y ~/.config/sops/age/keys.txt` prints its
   public key.
2. Add `<name>: &<name> age1…` to `recipients:` and `*<name>` to every rule.
3. `make sops-updatekeys`, then commit `.sops.yaml` and the re-keyed files.
   `make lint-sops` passes only when every file carries the new key.

### Retire a device (or after it is lost)

1. Remove its `*<name>` from every rule and its line from `recipients:`.
2. `make sops-updatekeys`, then `make sops-rotate`.
3. Commit; `make lint-sops` passes.
4. Delete the private key wherever it still exists.
5. If the device was lost rather than retired, change the secret values
   (see Limits).

### Switch a cluster's key

`make -C kubernetes secret CLUSTER=<cluster>` replaces the cluster's
`sops-age` Secret with its Bitwarden item, read on stdin. It refuses while
Bitwarden is locked and when the read holds no key, so the Secret is never
emptied. While files may still be encrypted only to the outgoing key, keep
both keys in the Secret:

```bash
export BW_SESSION=$(bw unlock --raw)
make -C kubernetes secret AGE_KEY_EXTRA_FILE=<outgoing key file>
flux reconcile kustomization flux-system --with-source
flux get kustomizations          # every one Ready
```

Rollback: the target always reads Bitwarden, so put the outgoing key back
directly:

```bash
kubectl --context <cluster> -n flux-system create secret generic sops-age \
  --from-file=age.agekey=<outgoing key file> --dry-run=client -o yaml \
  | kubectl --context <cluster> apply --server-side --force-conflicts -f -
```

### Use the recovery key

With every device lost, from any machine with sops and the Bitwarden CLI:

```bash
bw config server https://vault.bitwarden.eu
export BW_SESSION=$(bw unlock --raw)
export SOPS_AGE_KEY_CMD="bw get notes 'homelab sops recovery'"
```

Then add a new device key as above. To prove the recovery key alone, run
the check below with `SOPS_AGE_KEY_CMD` in place of a key file.

### Check that a key decrypts

sops also loads its default key file, `$XDG_CONFIG_HOME/sops/age/keys.txt`
(on Linux that is the device key's own path), whatever `SOPS_AGE_KEY_FILE`
says. A proof of one key therefore points `XDG_CONFIG_HOME` at an empty
directory; without it, a retired key appears to decrypt on the Pi. Decrypt to
`/dev/null`, so no value is printed:

```bash
XDG_CONFIG_HOME=$(mktemp -d) SOPS_AGE_KEY_FILE=<key file> \
  sops -d ansible/inventory/group_vars/dns.sops.yaml >/dev/null && echo ok
```

A cluster key decrypts its `kubernetes/` tree and fails on
`ansible/inventory/group_vars/dns.sops.yaml`; both results are its proof.
