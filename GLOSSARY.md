# Iceberg Data Platform

A data platform where teams keep their data in Apache Iceberg databases, load and build it with extensions, and let people and agents use it with their own permissions.

## Language

### Teams and access

**Team**:
A group of **Users** who own **Databases** together, each holding one role in it.
_Avoid_: group, organization

**User**:
A person with platform access, a member of one or more **Teams**.
_Avoid_: account (that is the sign-in), principal

**Environment**:
Development, acceptance or production. Every **Team** has the same three.
_Avoid_: stage, tier

**Automation principal**:
The service account through which one extension acts for one **Team** in one **Environment**.
_Avoid_: service user, bot

### Data

**Database**:
One Iceberg catalog with its own storage, owned by one **Team** in one **Environment**.
_Avoid_: catalog (in user-facing text), warehouse

**Namespace**:
A folder of **Tables** and **Views** inside a **Database**, such as `bronze` or `silver`.
_Avoid_: schema

**Table**:
Iceberg data addressed by its **Database**, **Namespace** and name.

**View**:
A stored query over **Tables**, addressed like a **Table**.

**Semantic model**:
Agreed metrics and dimensions over **Tables**, which people and agents query by name.
_Avoid_: model (outside the team workspace), metrics layer

**Data share**:
Read access to chosen objects of one **Database**, for another **Team**, an external party or a data catalog.
_Avoid_: grant, export

**Saved query**:
A SQL query a **Team** keeps for one **Environment**.

### Producing data

**Producer**:
Whatever last wrote a **Table**: an **Ingestion**, a **Replication**, a dbt **Project**, a Machine Learning **Model**, or a person.
_Avoid_: owner (that is the **Team**)

**Source system**:
A system outside the platform that an **Ingestion** or a **Replication** reads, such as a REST API or a database.
_Avoid_: source (alone), upstream

**Lineage**:
The **Tables** and **Source systems** a **Table** was made from, across **Producers**.
_Avoid_: dependencies; and lineage for a dbt **Project**'s internal **Pipeline**

**Run**:
One recorded execution of a **Producer**'s work, with a status, logs and results.
_Avoid_: job, execution, load

**Schedule**:
A cron on which **Runs** start.

**Promote**:
To move a **Plan** to the next **Environment**. Only that.

### Ingestion

**Ingestion**:
A definition that loads one **Source system** into a **Namespace**, with its secrets, **Schedule** and **Runs**.
_Avoid_: pipeline, connector, feed, load

**Template**:
A complete example **Ingestion** or **Replication** definition per source type, to adapt.

### Replication

**Replication**:
A definition that copies the tables of a source database, and then its changes, into a **Namespace**.
_Avoid_: sync, CDC job

### dbt

**Project**:
A dbt project whose models build **Tables** in a **Database**, kept in Git with branches.
_Avoid_: repository

**Pipeline**:
The graph of models a **Project** builds, as the dbt app shows it.
_Avoid_ for an **Ingestion**.

**Node**:
One model, seed, snapshot or test in a **Pipeline**.

### Maintenance

**Policy**:
Maintenance's settings for one **Database**, with its exclusions and its **Schedule**.

**Table health**:
What the last maintenance **Runs** found about a **Table**: snapshots, small files, delete files and manifests.

### Machine Learning

**Profile**:
A **Table** as machine learning sees it: each column's kind, role and statistics, and the findings.

**Plan**:
What to learn from which **Table**, approved by a person, kept in versions.
_Avoid_: experiment, config

**Model**:
What one **Plan** version trained, with its report and verdict.
_Avoid_: model for an **LLM** or a **Semantic model**

**Prediction**:
A **Model**'s answer for one row, written to a **Table** with its reasons.
_Avoid_: score, inference

### Conversational BI and Evaluations

**LLM**:
The language model an agent or judge uses.
_Avoid_: model

**Question set**:
Versioned test questions for an agent that answers from a **Semantic model**.
_Avoid_: test suite, benchmark

**Review**:
A live conversation that failed a check, waiting for a person to judge it.

**Live evaluation**:
Scoring a sample of a **Team**'s real conversations on a **Schedule**.

### Notebooks

**Notebook**:
A marimo file in the **Team**'s shared folder.

**Session**:
A running, isolated instance in which a person opens **Notebooks** for one **Database**.
_Avoid_: notebook (for the running instance), kernel
