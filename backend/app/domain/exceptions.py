class DomainError(Exception):
    """Base exception for all domain and application rule violations."""

    def __init__(self, message: str, *, code: str = "domain_error") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class ValidationError(DomainError):
    def __init__(self, message: str, *, code: str = "validation_error") -> None:
        super().__init__(message, code=code)


class NotFoundError(DomainError):
    def __init__(self, message: str, *, code: str = "not_found") -> None:
        super().__init__(message, code=code)


class ConflictError(DomainError):
    def __init__(self, message: str, *, code: str = "conflict") -> None:
        super().__init__(message, code=code)


class UnauthorizedError(DomainError):
    def __init__(self, message: str, *, code: str = "unauthorized") -> None:
        super().__init__(message, code=code)


class ForbiddenError(DomainError):
    def __init__(self, message: str, *, code: str = "forbidden") -> None:
        super().__init__(message, code=code)


class ServiceUnavailableError(DomainError):
    def __init__(self, message: str, *, code: str = "service_unavailable") -> None:
        super().__init__(message, code=code)
