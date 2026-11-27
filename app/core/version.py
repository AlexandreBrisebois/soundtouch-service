import os


def get_version_info() -> dict[str, str]:
    """Return deployed application version and commit metadata."""
    return {
        "version": os.getenv("WISP_VERSION", "dev"),
        "commit": os.getenv("WISP_COMMIT", "unknown"),
    }
