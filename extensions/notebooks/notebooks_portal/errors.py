"""One error type for REST and MCP: a status, a readable message and a stable machine code."""

CODES = {
    400: "invalid_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "too_large",
    422: "invalid_request",
    429: "busy",
    500: "internal_error",
    502: "platform_error",
    503: "unavailable",
    504: "timeout",
}


class NotebooksError(Exception):
    def __init__(self, status: int, message: str, code: str | None = None, detail=None):
        super().__init__(message)
        self.status = status
        self.code = code or CODES.get(status, "internal_error")
        self.detail = detail

    def body(self):
        return {"error": str(self), "code": self.code, **({"detail": self.detail} if self.detail else {})}
