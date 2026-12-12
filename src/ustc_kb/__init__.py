"""USTC Guidelines deterministic knowledge facility (`ustc-kb`)."""

__version__ = "0.1.0"

EXIT_OK = 0
EXIT_RUNTIME = 1
EXIT_VALIDATION = 2
EXIT_POLICY_REDLINE = 3
EXIT_MISSING_DEP = 4


class FacilityError(Exception):
    """Base error carrying a semantic CLI exit code and machine-readable code."""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int = EXIT_RUNTIME,
        code: str = "RUNTIME_ERROR",
        details: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code
        self.code = code
        self.details = details or {}


class ValidationError(FacilityError):
    def __init__(self, message: str, *, code: str = "VALIDATION_ERROR", details: dict | None = None) -> None:
        super().__init__(message, exit_code=EXIT_VALIDATION, code=code, details=details)


class PolicyRedlineError(FacilityError):
    def __init__(self, message: str, *, code: str = "POLICY_REDLINE", details: dict | None = None) -> None:
        super().__init__(message, exit_code=EXIT_POLICY_REDLINE, code=code, details=details)


class MissingDependencyError(FacilityError):
    def __init__(self, message: str, *, code: str = "MISSING_DEPENDENCY", details: dict | None = None) -> None:
        super().__init__(message, exit_code=EXIT_MISSING_DEP, code=code, details=details)
