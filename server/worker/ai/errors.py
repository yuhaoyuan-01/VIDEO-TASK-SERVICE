class PermanentTaskError(Exception):
    """A task failure that retrying the same input will not fix."""
