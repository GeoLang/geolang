import os


def tiletopia_url() -> str:
    return os.environ.get("TILETOPIA_URL", "http://tiletopia:3000").rstrip("/")
