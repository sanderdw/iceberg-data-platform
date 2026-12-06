import os

import uvicorn

from .app import create_worker_app


def main():
    uvicorn.run(
        create_worker_app(),
        host=os.environ.get("SQL_WORKER_HOST", "0.0.0.0"),
        port=int(os.environ.get("SQL_WORKER_PORT", "3021")),
    )


if __name__ == "__main__":
    main()
