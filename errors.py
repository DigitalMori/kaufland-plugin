"""Plugin errors (SRP: exception types only)."""

from app.core.exceptions import BusinessRuleViolationError, EntityNotFoundError


class KauflandNotConfiguredError(BusinessRuleViolationError):
    pass


class KauflandShipmentError(BusinessRuleViolationError):
    pass


class KauflandOrderNotFoundError(EntityNotFoundError):
    pass
