"""Custom domain exceptions for the APC Membership Extraction System."""


class APCSystemError(Exception):
    """Base exception for application errors."""


class ConfigurationError(APCSystemError):
    """Raised when configuration or credentials are invalid or missing."""


class SecurityError(APCSystemError):
    """Raised on credential encryption/decryption or access issues."""


class PortalConnectionError(APCSystemError):
    """Raised when the portal is unreachable or times out."""


class AuthenticationError(APCSystemError):
    """Raised when portal login fails."""


class VerificationRequiredError(APCSystemError):
    """Raised when CAPTCHA, OTP, or 2FA requires manual administrator action."""


class SessionExpiredError(APCSystemError):
    """Raised when the authenticated portal session has expired."""


class NavigationError(APCSystemError):
    """Raised when expected portal UI elements or routes cannot be found."""


class ExtractionError(APCSystemError):
    """Raised when record extraction or validation fails."""


class JobCancelledError(APCSystemError):
    """Raised when an extraction job is cancelled by the user."""


class JobPausedError(APCSystemError):
    """Raised when an extraction job is paused at a safe checkpoint."""


class ReportGenerationError(APCSystemError):
    """Raised when Excel, Word, or JSON generation fails."""
