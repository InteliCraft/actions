#!/usr/bin/env python3
"""Tells the Intelicraft marketplace about a release the action attached.

Requests a GitHub Actions OIDC token for the marketplace's URL (the job
needs `id-token: write`, which the attestation step needs anyway) and
sends it with the tag and the asset's name to `<marketplace>/v1/publish`.
The marketplace downloads the asset from the release, checks it and its
build provenance attestation, and lists the version within seconds.

Environment:
  MARKETPLACE_URL   e.g. https://plugins.intelicraft.dev
  TAG               the release tag
  ASSET             the packed zip (a path; only its name is sent)
  ACTIONS_ID_TOKEN_REQUEST_URL, ACTIONS_ID_TOKEN_REQUEST_TOKEN
                    set by GitHub Actions when the job may request tokens
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ATTEMPTS = 4
TIMEOUT = 120


class Failure(Exception):
    """The release was not published; the message says why."""


class NotRegistered(Exception):
    """The repository is not (yet) a registered plugin."""


def oidc_token(audience: str, env: dict[str, str]) -> str:
    url = env.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    bearer = env.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not bearer:
        raise Failure(
            "this job cannot request an OIDC token: give the workflow "
            "`permissions: id-token: write`"
        )
    separator = "&" if "?" in url else "?"
    request = urllib.request.Request(
        f"{url}{separator}audience={urllib.parse.quote(audience, safe='')}",
        headers={"Authorization": f"Bearer {bearer}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        token = json.load(response).get("value")
    if not token:
        raise Failure("GitHub returned no OIDC token")
    return token


def publish(
    marketplace: str,
    tag: str,
    asset: str,
    token: str,
    *,
    opener=urllib.request.urlopen,
    sleep=time.sleep,
) -> dict:
    """POSTs the release; returns the listed version. Retries 5xx and
    network errors, since publishing the same asset again is a no-op."""
    body = json.dumps({"tag": tag, "asset": asset}).encode()
    last = "no attempt"
    for attempt in range(1, ATTEMPTS + 1):
        request = urllib.request.Request(
            f"{marketplace}/v1/publish",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "InteliCraft-actions-publish",
            },
        )
        try:
            with opener(request, timeout=TIMEOUT) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            text = error.read().decode(errors="replace")
            try:
                detail = json.loads(text)
            except ValueError:
                detail = {"message": text.strip()[:500]}
            code = detail.get("error", "")
            message = detail.get("message") or error.reason
            if error.code == 403 and code == "not_registered":
                raise NotRegistered(message) from None
            if error.code < 500:
                raise Failure(f"{error.code} {code}: {message}") from None
            last = f"{error.code} {code}: {message}"
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            last = str(getattr(error, "reason", error))
        if attempt < ATTEMPTS:
            sleep(5 * 2 ** (attempt - 1))
    raise Failure(f"the marketplace did not answer after {ATTEMPTS} attempts: {last}")


def main(env: dict[str, str] | None = None) -> int:
    env = dict(os.environ) if env is None else env
    marketplace = env.get("MARKETPLACE_URL", "").rstrip("/")
    if not marketplace:
        print("No marketplace-url; not telling a marketplace about the release.")
        return 0
    tag = env["TAG"]
    asset = Path(env["ASSET"]).name
    summary = env.get("GITHUB_STEP_SUMMARY")
    try:
        version = publish(marketplace, tag, asset, oidc_token(marketplace, env))
    except NotRegistered as error:
        print(
            f"::warning title=Not in the marketplace yet::{error}. Register the plugin "
            "with a pull request to https://github.com/InteliCraft/plugins, then re-run "
            "this job to list this release."
        )
        return 0
    except Failure as error:
        print(f"::error title=Marketplace publish failed::{error}")
        return 1
    listed = version.get("version", "?")
    print(f"Listed {asset} as version {listed} on {marketplace}.")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write(f"Listed `{asset}` as version {listed} on {marketplace}.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
