# Roles and permissions

A user holds one role per team, and that role applies to every database the team owns, in every environment. Access is the union over all of a user's teams. [Teams, environments and roles](../teams-and-environments.md) explains the model.

## Team roles

| Role | Portal label | Access to every database of that team |
| --- | --- | --- |
| `reader` | Read | Read namespaces, tables, views, semantic models and data |
| `writer` | Read & write | Also create and write namespaces, tables and views, and publish and delete semantic models |
| `admin` | Administrator | Also manage catalog access, create, rename and delete the team's databases, and manage data shares |

## Platform administration

Portal administration is the Keycloak client role `iceberg-admin/platform-admin`. No team role grants it, including Administrator. It is needed to change anything on the administration portal and for its MCP server. A team Administrator can sign in to the administration portal with read-only access to all of it; see the [administration guide](../admin-guide.md#read-only-access-for-team-administrators).

## Recipients of a data share

| Recipient | Access |
| --- | --- |
| Another team | Its current and future members read the selected objects with their own accounts, whatever their role in that team |
| External party | The share's client credential reads the selected objects |
| Listed in a data catalog | Nothing: a listing publishes metadata only |

See [data shares](../data-shares.md).

## Extensions

Each extension checks the same team role. Only a team Administrator enables an extension for an environment; that creates the team's service account there.

| Extension | reader | writer | admin |
| --- | --- | --- | --- |
| [Conversational BI](../conversational-bi.md) | Ask questions about the team's models and the models shared with it | as reader | Also enable the environment |
| [Evaluations](../evaluations.md) | View question sets, runs, results, schedules and the review queue | Also create, edit and delete question sets, run them in development, and review live conversations | Also enable environments, work in acceptance and production, schedule runs, switch live evaluation on and off |
| [Machine Learning](../machine-learning.md) | View profiles, plans, runs, models and their reports | Also profile tables, write plans and delete them in development, train, set thresholds, score tables and promote to acceptance | Also enable environments, work in production, delete plans in acceptance and production, and delete models |
| [dbt pipelines](../dbt.md) | View projects, files, runs, schedules and pipelines; compile, preview and test | Also create projects and branches, commit to and delete branches, build any branch in development and `main` in acceptance and production, stop runs, schedule development | Also merge to `main`, enable environments, schedule acceptance and production, delete projects |
| [Ingestion (dlt)](../ingestion.md) | View ingestions, runs, logs and schedules; validate a definition | Also run and preview ingestions and stop runs | Also create, change and delete ingestions, set secrets and schedules, enable environments |
| [Replication (OLake)](../replication.md) (beta) | View replications, source checks, runs, logs and schedules; validate a definition | Also check sources, run replications and stop runs | Also create, change and delete replications, choose tables, set the password and schedules, enable environments |
| [Maintenance](../maintenance.md) (beta) | View table health, policies, runs and logs | Also check health, dry-run and run maintenance, stop runs | Also set and remove policies and schedules, enable environments |
| [OpenMetadata](../openmetadata.md) | - | - | List the team's data shares; OpenMetadata decides who sees them |
