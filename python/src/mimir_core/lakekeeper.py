"""A pyiceberg catalog for a Lakekeeper warehouse, on a cluster and on a laptop.

On a cluster the pod logs in as a machine user, from these environment
variables: LAKEKEEPER_MACHINE_CLIENT_ID, LAKEKEEPER_MACHINE_CLIENT_SECRET,
LAKEKEEPER_MACHINE_TENANT_ID and LAKEKEEPER_CLIENT_ID (the Lakekeeper app the
token is for).

Elsewhere a person's own LAKEKEEPER_TOKEN and S3 keys are read from the
environment or a .env file, asked for when missing, and saved to that file.
Reading the file needs python-dotenv (the `local` extra).
"""

import os
from getpass import getpass
from pathlib import Path

from loguru import logger
from pyiceberg.catalog import Catalog, load_catalog
from pyiceberg.exceptions import UnauthorizedError


def on_cluster() -> bool:
    return "KUBERNETES_SERVICE_HOST" in os.environ


def catalog(url: str, warehouse: str, *, dotenv: Path, s3_hint: str | None = None) -> Catalog:
    """The catalog of `warehouse` at the Lakekeeper `url`.

    `dotenv` is where a local run keeps its credentials, and `s3_hint` is
    shown when it has to ask for the S3 keys: which keys, from where.
    """
    uri = f"{url}/catalog"
    if on_cluster():
        # ponytail: Entra ID only; take the token URL as an argument when another identity provider shows up
        tenant = os.environ["LAKEKEEPER_MACHINE_TENANT_ID"]
        # pyiceberg refreshes this token itself, which a static one cannot survive: a run can outlive it
        auth = {
            "type": "oauth2",
            "oauth2": {
                "client_id": os.environ["LAKEKEEPER_MACHINE_CLIENT_ID"],
                "client_secret": os.environ["LAKEKEEPER_MACHINE_CLIENT_SECRET"],
                "token_url": f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
                "scope": f"api://{os.environ['LAKEKEEPER_CLIENT_ID']}/.default",
            },
        }
        # pyiceberg types every property as a string, yet takes this mapping
        return load_catalog(warehouse, type="rest", uri=uri, warehouse=warehouse, auth=auth)  # type: ignore[arg-type]

    load_env(dotenv)
    local_env("AWS_ACCESS_KEY_ID", "Enter AWS_ACCESS_KEY_ID: ", dotenv, s3_hint)
    local_env("AWS_SECRET_ACCESS_KEY", "Enter AWS_SECRET_ACCESS_KEY: ", dotenv)
    try:
        return load_catalog(warehouse, type="rest", uri=uri, warehouse=warehouse, token=token(url, dotenv))
    except UnauthorizedError:
        logger.warning("Lakekeeper token has expired, create a new one")
        save_env("LAKEKEEPER_TOKEN", None, dotenv)
        return load_catalog(warehouse, type="rest", uri=uri, warehouse=warehouse, token=token(url, dotenv))


def token(url: str, dotenv: Path) -> str:
    """A person's Lakekeeper token, for a local run."""
    load_env(dotenv)
    return local_env(
        "LAKEKEEPER_TOKEN",
        "Paste your Lakekeeper token: ",
        dotenv,
        f"No LAKEKEEPER_TOKEN found. Create one at {url}: your profile (top right) -> Create Token",
    )


def load_env(dotenv: Path) -> None:
    # Only local runs come here, so the import stays out of the cluster's image
    from dotenv import load_dotenv

    load_dotenv(dotenv)


def local_env(var: str, prompt: str, dotenv: Path, info: str | None = None) -> str:
    """`var` from the environment, otherwise asked for and saved to `dotenv`."""
    if value := os.environ.get(var):
        return value
    if info:
        logger.info(info)
    if not (value := getpass(prompt).strip()):
        raise RuntimeError(f"No value given for {var}")
    save_env(var, value, dotenv)
    return value


def save_env(var: str, value: str | None, dotenv: Path) -> None:
    """Set `var` in this process and in `dotenv`, or remove it from both when `value` is None."""
    lines = dotenv.read_text().splitlines() if dotenv.exists() else []
    lines = [line for line in lines if not line.startswith(f"{var}=")]
    if value is None:
        os.environ.pop(var, None)
    else:
        os.environ[var] = value
        lines.append(f"{var}={value}")
    # Before the first write, so the credentials are never readable by others
    dotenv.touch(mode=0o600)
    dotenv.write_text("\n".join(lines) + "\n" if lines else "")
