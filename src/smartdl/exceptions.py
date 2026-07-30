"""Custom exceptions for Smart Downloads."""


class SmartDLError(Exception):
    """Base exception for Smart Downloads."""


class ConfigError(SmartDLError):
    """Raised when config.toml is missing or invalid."""


class AuthError(SmartDLError):
    """Raised when OAuth authentication fails."""


class EmptySourceError(SmartDLError):
    """Raised when both source sets (recent + top) are empty."""
