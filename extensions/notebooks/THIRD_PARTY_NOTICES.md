# Third-Party Notices

Iceberg Notebooks bundles or depends on Apache-2.0, MIT, BSD-3-Clause, and ISC open-source packages, including:

- marimo (Apache-2.0)
- Apache Iceberg / PyIceberg (Apache-2.0)
- DuckDB (MIT)
- Polars (MIT)
- dlt (Apache-2.0)
- FastAPI (MIT)
- Uvicorn (BSD-3-Clause)
- HTTPX (BSD-3-Clause)
- MCP Python SDK (MIT)

`runner/notebook/examples/flights.yaml` is the unchanged Apache Ossie (incubating)
flights example from [commit c1a33181c815852f059ce7986729612332240ff8](https://github.com/apache/ossie/blob/c1a33181c815852f059ce7986729612332240ff8/examples/flights.yaml),
licensed under Apache-2.0. Its license header is retained and the upstream NOTICE is
included beside it as `OSSIE-NOTICE.txt`: Copyright 2026 The Apache Software Foundation.
These files are bundled in the runner image and copied into a team's notebook folder with the examples.
`flights.product.yaml`, the generator and notebooks are local demonstration additions.
