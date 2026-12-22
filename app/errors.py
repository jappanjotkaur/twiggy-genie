from typing import Any


class DomainError(Exception):
    """A business-rule failure with a stable machine-readable code."""

    status_code = 400

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None, status_code: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        if status_code:
            self.status_code = status_code

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            out["details"] = self.details
        return out


class NotFound(DomainError):
    status_code = 404

    def __init__(self, what: str, ident: str):
        super().__init__("NOT_FOUND", f"{what} {ident} not found")


class Unauthorized(DomainError):
    status_code = 401

    def __init__(self, message: str = "Missing or invalid bearer token"):
        super().__init__("UNAUTHORIZED", message)
