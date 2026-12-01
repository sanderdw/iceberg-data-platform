# Third-party notices

The Machine Learning extension is licensed under Apache-2.0. Bundled font files retain their original SIL
Open Font License 1.1 and copyright notices:

| Asset | Upstream project | Included license |
| --- | --- | --- |
| Doto | [Doto](https://github.com/oliverlalan/Doto) | [doto-OFL.txt](web/public/fonts/doto-OFL.txt) |
| Space Grotesk | [Space Grotesk](https://github.com/floriankarsten/space-grotesk) | [space-grotesk-OFL.txt](web/public/fonts/space-grotesk-OFL.txt) |
| Space Mono | [Google Fonts](https://github.com/google/fonts/tree/main/ofl/spacemono) | [space-mono-OFL.txt](web/public/fonts/space-mono-OFL.txt) |

Python and npm dependencies are resolved from `uv.lock`, `web/package-lock.json` and
`runtime/package-lock.json`. Among them:

| Component | License | Used for |
| --- | --- | --- |
| scikit-learn | BSD-3-Clause | Preprocessing, linear models, cross-validation and metrics in the runner |
| XGBoost | Apache-2.0 | Gradient boosting in the runner |
| NumPy | BSD-3-Clause | Arrays, and predictions of linear models from their JSON files |
| PyIceberg, PyArrow | Apache-2.0 | Reading tables and writing results |
| DuckDB | MIT | Reading views |
| Pydantic AI, pydantic-evals | MIT | The teacher agent and the agent evaluation |
| FastAPI, MCP Python SDK | MIT | The REST API and the MCP server |
| Docker SDK for Python | Apache-2.0 | The launcher on Docker |
| CopilotKit, React, Chart.js, AG-UI | MIT | The chat UI and its runtime |

Their upstream licenses remain applicable. Container images built here include the installed
dependencies and their distribution metadata.
