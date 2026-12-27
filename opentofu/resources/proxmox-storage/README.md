# proxmox-storage

The Proxmox storage `voyager`: ISO images on Voyager's SMB share `proxmox`,
for all four nodes. Design: `docs/design/proxmox-storage.md`.

`secrets.env` (SOPS, dotenv) holds `TF_VAR_smb_password`, the password of the
TrueNAS user `proxmox`. The Makefile evals the file, so keep the password to
letters and digits.

To create or rotate the password, from the repo root:

```sh
f=opentofu/resources/proxmox-storage/secrets.env
printf 'TF_VAR_smb_password=%s\n' "$(openssl rand -hex 24)" \
  | sops encrypt --input-type dotenv --output-type dotenv --filename-override "$f" /dev/stdin > "$f.tmp" \
  && mv "$f.tmp" "$f"
```

Copy it to the clipboard for TrueNAS (macOS), without printing it:

```sh
sops -d --extract '["TF_VAR_smb_password"]' opentofu/resources/proxmox-storage/secrets.env | pbcopy
```

Set it on the TrueNAS user, then run `make -C opentofu apply LIMIT=proxmox-storage`.
