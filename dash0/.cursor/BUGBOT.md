# Bugbot Rules

## Assets under `dash0/assets/` need a meaningful name and description

Every asset here is rolled out to every OpenTelemetry demo organization, where
prospects and customers see it. Flag an added or changed asset when its name
or description is missing, empty, or a placeholder.

| Kind | Name | Description |
| --- | --- | --- |
| `PersesDashboard`, `Dashboard` | `spec.display.name` | `spec.display.description` |
| `Dash0View` | `spec.display.name` | `spec.display.description` |
| `Dash0SyntheticCheck` | `spec.display.name` | `metadata.description` |
| `PrometheusRule` | `<group name> - <alert name>`, which `dash0 apply` builds | `annotations.summary` and `annotations.description` on the alert |
| `CheckRule` | `name` | `annotations.summary` and `annotations.description` |
| `SLO` | `spec.displayName`, or `metadata.name` | `spec.description` |

Placeholders to flag:

- UI defaults: `New dashboard`, `Untitled`, names ending in `(Clone)` or
  `-copy`
- a UUID or other generated ID as the name, e.g.
  `429033b1-1408-4f04-a953-f8e62f4d11dd`
- test or personal names: `test`, `loadtest`, `TEMP`, `my-custom-view`, a
  person's name
- a generic `PrometheusRule` group name such as `Alerting`, which prefixes
  every check rule name
- a description that only repeats the name

A good name says what the asset shows or checks, scoped to the demo service
(`product-catalog - Spans`). A good description says what it covers and, for a
check, what a failure means.

Also flag a name that refers to one organization or cloud (`GCP Dev`), because
the same file is applied to every organization.

Avoid false positives:

- `metadata.name` on views and synthetic checks is an internal slug, not the
  display name. Do not flag slugs like `product-catalog-spans`.
- Do not flag files outside `dash0/assets/`.
