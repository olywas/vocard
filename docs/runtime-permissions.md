# TrueNAS compact startup

The two services use the same image. Audio mounts the existing data directory at `/config`. Web mounts only its `web` subdirectory at `/config:ro`. Keep both services at UID and GID 568. Never start a second audio service on the same database.

For a new installation, prepare the data directory and its `web` subdirectory before starting Compose. Both should belong to 568:568 with mode `0700`. [Docker can create missing host paths](https://docs.docker.com/engine/storage/bind-mounts/#syntax) with a different owner. For an upgrade, keep the existing database and matching `.runtime-secrets.json`. Back up the entire stopped data directory first. Pull the same updated image for both services and recreate them together.

## How keys are published

Audio checks the owner and mode of the exchange directory. It requests `0600` for a new temporary key file and checks the result before writing the two dashboard keys. Compact mode accepts `0600` and `0700` on a regular file owned by the service account with one link. The extra execute bit applies only to the owner. The application reads JSON as data. These mode checks cannot audit all named ACL entries, so restrict the dataset to trusted accounts.

Audio replaces the previous exchange file atomically. It never imports keys from an old `web.json`. If an older copy is owner-writable with broad read permissions, the dashboard waits for audio to replace it without reading its contents. Existing group-writable key files, symlinks, hard links and foreign owners fail validation. No recursive permission changes are made.

## Startup errors

- `RUNTIME_LINK_TEMP_PERMISSIONS` means the new empty exchange file could not be secured. Check the inherited permissions of the web directory. The old exchange stays in place. In 1.4.1 this could produce `RUNTIME_LINK_PERMISSIONS` even with no `web.json` present.
- `RUNTIME_LINK_PERMISSIONS` means an existing path failed validation. Check the reported owner, mode and link count. The exchange and its report directories require `0700`.
- `RUNTIME_LINK_TIMEOUT` means the dashboard waited 120 seconds for keys. Check the audio log and the two mounts first. Record the release and incident reference. Keep credentials and key files private.
- `RUNTIME_SECRETS_MISSING` means the private credentials are missing. Restore the matching backup. Do not initialize a new database over existing data.
