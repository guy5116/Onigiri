"""Errors that are shown to people. The message says what happened, the hint what to do."""


class OnigiriError(Exception):
    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.message = message
        self.hint = hint


class ThemeError(OnigiriError):
    """A theme file is missing, unreadable, or holds a value that is not allowed."""


class TargetError(OnigiriError):
    """One app's config could not be themed. Raised before anything is written."""


class ConflictError(OnigiriError):
    """A file changed under us, or holds edits that would be lost."""


class ApplyError(OnigiriError):
    """Writing failed. Everything already written has been put back unless the message says otherwise."""


class BackupError(OnigiriError):
    """A backup is missing, damaged, or refers to places it must not touch."""


class BootError(OnigiriError):
    """The boot menu or splash could not be changed."""

    safe_to_restart: bool | None = None  # None: nobody knows
