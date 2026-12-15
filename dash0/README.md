# Dash0 assets for the OpenTelemetry demo organizations

[`.github/workflows/dash0-sync.yml`](../.github/workflows/dash0-sync.yml)
reconciles every OpenTelemetry demo organization with `assets/`:

- Pull request: `dash0 diff` per organization, plus the assets prune would delete.
- Push to `main`: `dash0 apply`, then prune deletes every asset that is not in
  `assets/` in the organizations with `prune: true` in the matrix.
- Daily at 03:00 UTC: the same as a push to `main`.
- A failed run outside a pull request posts to `#demo`.
- Manual run: plan by default, apply with `dry_run` unchecked.

## Adding an asset

1. Export it: `dash0 <type> get <id> -o yaml > assets/<type>/<name>.yaml`.
2. Set the key `dash0 apply` upserts on, or the asset is created anew on every
   run and prune cannot match it:

   | Kind | Key |
   | --- | --- |
   | Dashboard, SLO, spam filter, sampling, signal-to-metrics, eval | `metadata.labels["dash0.com/origin"]` |
   | View, synthetic check, PersesDashboard, PrometheusRule | `metadata.labels["dash0.com/id"]` |
   | CheckRule | top-level `id`, and add `kind: CheckRule` (exports omit it) |

   Check rule, synthetic check and view IDs are unique across organizations,
   so the sync replaces them with `uuid5(NAMESPACE_URL, "<org>/<id>")` for each
   organization. Synthetic check IDs keep their `dash0synth` prefix.

3. Give it a name and description that make sense in every organization; see
   [`.cursor/BUGBOT.md`](.cursor/BUGBOT.md) for the fields and what review flags.
4. Run `pipx run dash0/sync.py validate` locally.

Plan against one organization locally:

```bash
DASH0_ORG=<org> DASH0_PROFILE=<profile> DASH0_API_URL=<api-url> DASH0_DATASET=default \
  pipx run dash0/sync.py plan
```

## Adding an organization

Add a matrix entry with the organization's name, its regional API URL and a
repository secret holding a static auth token with the configuration
permission. A token used against another region's host fails with HTTP 421.
Renaming an entry changes the organization's asset IDs.
