# Production deployment

Same release path as TCE-dashboard:

```text
WF-03 (manual, master) -> test + build ARM64 -> GHCR prod-v<VERSION>-<sha>
  -> blue-release-requested -> platform-infra pins the digest -> reconcile-vps -> K3s
```

platform-infra owns the manifests (`apps/blue-xchange`) and is the only thing that
applies to the cluster.

## Why Blue is different: the Telegram session

`/data/tg.session` is a logged-in Telegram user account. Treat it like a password.

- **One process at a time.** Telegram can revoke a session used from two places,
  and two workers would each post the same signal, which TCE could trade twice. Hence `replicas: 1` at most
  and `Recreate`, never `RollingUpdate`. Compose and K3s must never both run.
- **It lives only on the `blue-data` volume.** Deleting the PVC or the
  `blue-prod` namespace deletes the login.
- **`session-guard` runs first.** It stops the rollout if the file is missing,
  corrupt or not logged in, and keeps the last 5 copies in `/data/session-backups`.
- **The pod is Ready only after Telegram accepts the session.**
- **SIGTERM drains for up to 45s**, so a deploy does not drop a copy in progress.

Every deploy has a short gap. Signals that arrive during it are not copied, so TCE does not trade them.

## Before every deploy

- [ ] `ENABLE_HISTORY_CLONE=false` once the first backfill is finished. Messages
      forwarded live are not recorded in the backfill checkpoint, so restarting
      with it enabled posts them to the destination channels again. With it
      disabled, messages that arrive during the gap are not forwarded.

Then bump `VERSION` if needed and run **WF-03 Blue Production Deploy** on `master`.

## One-time setup

1. This repository: secret `PLATFORM_INFRA_TOKEN` (same token as TCE-dashboard).
2. Merge the platform-infra onboarding PR. It creates the `blue-prod` namespace only.
3. In platform-infra run `reconcile-vps` with `mode=apply`,
   `target_app=blue-xchange`, `provision_credentials=true`.
4. Run WF-03 here. The digest gets pinned but nothing is deployed yet.
   `GHCR_READ_TOKEN` in platform-infra must be able to read `blue-xchange/worker`.
5. In platform-infra add `- ../../apps/blue-xchange/overlays/prod` to
   `environments/prod/kustomization.yaml`. This creates the volume and the
   Deployment at 0 replicas.

## One-time cutover from Docker Compose

Do this after the setup above, while the Deployment is still at `replicas: 0`.
Commands run on the VPS in the directory that holds `.env` and `data/`.

1. Create the runtime Secret. Unlike Compose, `--from-env-file` keeps quotes, so
   remove any quotes around values in `.env` first.

   ```bash
   kubectl -n blue-prod create secret generic blue-app-secrets --from-env-file=.env
   ```

2. Stop the old worker and leave it stopped.

   ```bash
   docker compose down
   ```

3. Take a backup outside the cluster.

   ```bash
   sudo cp -a data "data-backup-$(date +%Y%m%d)"
   ```

4. Copy the data into the volume through a temporary pod running as uid 1000.

   ```bash
   kubectl apply -f - <<'YAML'
   apiVersion: v1
   kind: Pod
   metadata: {name: blue-data-loader, namespace: blue-prod}
   spec:
     restartPolicy: Never
     securityContext: {runAsUser: 1000, runAsGroup: 1000, fsGroup: 1000}
     containers:
       - name: loader
         image: busybox:1.36
         command: ["sleep", "3600"]
         volumeMounts: [{name: data, mountPath: /data}]
     volumes:
       - {name: data, persistentVolumeClaim: {claimName: blue-data}}
   YAML
   ```

   ```bash
   kubectl -n blue-prod wait --for=condition=Ready pod/blue-data-loader --timeout=120s
   ```

   ```bash
   sudo tar -C data -cf - . | kubectl -n blue-prod exec -i blue-data-loader -- tar -C /data --no-same-owner -xf -
   ```

   ```bash
   kubectl -n blue-prod exec blue-data-loader -- ls -ln /data
   ```

   `tg.session` must be there and owned by `1000`. Then remove the loader:

   ```bash
   kubectl -n blue-prod delete pod blue-data-loader
   ```

5. For `/ask`, raise the worker's memory limit there from 512Mi to 1536Mi: a RAG run needs about
   700 MB, and hitting the limit can restart the worker. `GEMINI_API_KEY` must be in the Secret.
   Then set `replicas: 1` in platform-infra (`apps/blue-xchange/overlays/prod/deployment.yaml`).
6. Look for `SESSION_GUARD_OK` and `Telethon signed in as`:

   ```bash
   kubectl -n blue-prod logs deployment/blue-worker --all-containers --tail=50
   ```

## Rollback

- **Bad release:** re-pin the previous digest in platform-infra. The session is untouched.
- **Back to Compose:** set `replicas: 0`, wait until the pod is gone, copy `/data`
  back, and only then run `docker compose up -d`.
- **`SESSION_GUARD_FAILED`:** keep `replicas: 0` and restore a file from
  `/data/session-backups`. If Telegram revoked the session, no backup helps: log in
  again with `session_guide.md`.
