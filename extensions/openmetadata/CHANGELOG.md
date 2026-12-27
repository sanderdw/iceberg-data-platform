# Changelog

## 0.1.7 - 2026-12-27

- Updated FastAPI to 0.168.5 and the OpenTelemetry packages to 1.46.2.

## 0.1.6 - 2026-12-16

- **Images without pip or uv.** The image installs its packages at build time only. Base images are pinned by
  digest.

## 0.1.5 - 2026-12-08

- **Bridge contract 1.0.** Needs the platform 1.0.0 or later (Bridge contract `>=1.0,<2`); it no longer
  starts against a 0.9 platform. A Bridge error keeps its status and code (a 503 or 500 was 502).
- **Apache Ossie 0.3.0.dev0.** Listed semantic models follow [Ossie 0.3.0.dev0](https://github.com/apache/ossie/blob/main/core-spec/spec.md),
  as the Bridge contract 1.0 lists them. A dataset's own metrics become metrics too, named `DATASET__metric`.
  Keys and relationships name fields: a primary or foreign key lands on the columns its fields read, and only
  when each field reads one column. SQL shown for a field or metric is the portable `OSSIE_SQL_2026` first.
- **The health check names a failing sync.** `/api/health` stays 200 and now returns the sync state, the last
  error code (such as `incompatible_contract`) and the version, as the other extensions report their Bridge.

## 0.1.4 - 2026-11-18

- Updated dependencies, including FastAPI 0.162.4 and uv 0.13.8.

## 0.1.3 - 2026-11-09

- **OpenTelemetry.** With `OTEL_EXPORTER_OTLP_ENDPOINT` in `.env` the service sends its logs and traces over OTLP/HTTP, as the platform does. Off by default. See [Send logs and traces to OpenTelemetry](https://sanderdw.github.io/iceberg-data-platform/observability/).
- Updated dependencies.

## 0.1.2 - 2026-10-27

- Works with OpenMetadata 2.0.7.
- certifi 2026.10.23 removes the distrusted eMudhra emSign roots from the Python HTTP clients.
- Updated dependencies.

## 0.1.1 - 2026-10-14

- Its own installer adds the extension to an installed platform from the release:
  `install.sh` puts its files in the platform's `extensions/openmetadata`, registers it as a listing
  extension, writes `.env` and starts it, with Docker only. It asks for the OpenMetadata address and
  bot token, or takes `OM_URL`, `OM_JWT_TOKEN` and `OM_UI_URL` from the environment; `--demo` also
  starts a local OpenMetadata and fetches its bot token.
- `scripts.setup` takes the same settings from the environment, asks for the missing ones in a
  terminal, and `--demo` selects the local OpenMetadata through `COMPOSE_FILE` in `.env`.

## 0.1.0 - 2026-10-14

- First version of OpenMetadata for the Iceberg Data Platform, on Extension Bridge contract 0.1.1
  (capability `listings`, core 0.9.1).
- Publishes every data share that its owning team lists in the data catalog to OpenMetadata 2.0:
  a database service per environment, the database, its namespaces as schemas, and the listed
  tables and views with their columns, types, descriptions, partitioning and required columns.
- Semantic models become OpenMetadata metrics: description and synonyms, the SQL expression,
  the metric type from the outer aggregate (also with a FILTER clause or a constant
  scale, and `100 * … / …` as a percentage), and the model's fields as categorical or time
  dimensions. The tables a model reads are the metric's assets and its upstream lineage; primary
  and foreign keys of the model show on the tables when both ends are listed.
- Each listing is a data product in one domain, with the owning team as owner and the contact
  for access requests in its description. Lineage between listed tables comes from the
  producer conventions, such as dbt's.
- Metadata only: no data, view SQL, storage locations, snapshots or credentials leave the
  platform, and the extension never receives a catalog token.
- Unlisting, revoking or an expiry soft-deletes the tables and metrics and deletes the data
  product; listing it again restores the same entities. A full sync every 15 minutes publishes
  schema and semantic model edits and heals changes made in OpenMetadata.
- The user portal's **OpenMetadata** link opens the catalog (`OM_UI_URL`), or the sync status without it.
- The data product's description shows an ER diagram of the listed tables and their keys (an SVG, since open-source OpenMetadata draws none), with the same relationships as a table. Its schemas are assets too, so a schema page names the data product.
- Semantic models enrich the catalog: the data product describes each model (description, AI instructions, datasets, metrics); a glossary term per model, dataset and described field tags the tables and columns they read; tables add what their dataset means, and undocumented columns get their field's description, synonyms and AI context. Terms of models that are no longer listed are removed, with their tags.
- Field labels become tags of one classification (`<OM_DOMAIN> labels`), on the column and the field's glossary term; labels no listed model uses are removed. Dataset, field and metric AI context (instructions, examples) joins their descriptions.
- Descriptions follow the platform: a changed table, column, metric or data product description replaces the one in OpenMetadata; descriptions people add there where the platform has none stay.
- Tables that foreign keys refer to are published first, so a listing never fails on its own keys.
- Optional `compose.openmetadata.yaml` with a local OpenMetadata 2.0.5 server for demos, and
  `scripts.om_token` to write its bot token.
