import os


def load_env_file(path=".env"):
    """Load KEY=VALUE lines into the environment. Existing variables win.
    Lets scripts run on a PC without extra packages; containers use --env-file."""
    if not os.path.exists(path):
        return False
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key.strip(), value)
    return True
