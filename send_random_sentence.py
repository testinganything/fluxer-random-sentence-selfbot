#!/usr/bin/env python3
"""Send one randomly generated sentence to a Fluxer channel, then delete it.

Zero-dependency, REST-only selfbot sender. Configuration comes from the
environment so no account, channel, or instance identifier is stored in the
repository:

    FLUXER_USER_TOKEN       required, user session token (starts with flx_)
    FLUXER_CHANNEL_ID       required, numeric channel snowflake
    FLUXER_INSTANCE_ORIGIN  optional, defaults to https://fluxer.com

The free user-account message limit is 2,000 characters. Generated sentences
are far shorter, and the sender refuses to send anything over the cap.
Logs contain only the HTTP status, a safe error code, and the message
length -- never the token, channel ID, response body, or message ID.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
import uuid
from urllib.parse import urlsplit

FREE_TIER_MAX_MESSAGE_LENGTH = 2000
DEFAULT_INSTANCE_ORIGIN = "https://fluxer.com"
SUPPRESS_EMBEDS = 1 << 2
MAX_ATTEMPTS = 3
REQUEST_TIMEOUT_SECONDS = 20

SUBJECTS = [
    "the quiet lighthouse keeper",
    "a curious cartographer",
    "the old clockmaker",
    "a patient gardener",
    "the night train conductor",
    "a small robot with a brass key",
    "the harbour master",
    "a travelling violin maker",
    "the archivist of forgotten maps",
    "a cheerful beekeeper",
    "the lighthouse cat",
    "a meticulous kite builder",
    "the village astronomer",
    "a retired sea captain",
    "the keeper of the winter greenhouse",
    "a thoughtful locksmith",
    "the museum night guard",
    "a wandering storyteller",
    "the ferry pilot",
    "a careful watch repairer",
]

VERBS = [
    "counted",
    "polished",
    "followed",
    "sketched",
    "repaired",
    "planted",
    "measured",
    "carried",
    "listened to",
    "catalogued",
    "painted",
    "tuned",
    "mapped",
    "guarded",
    "arranged",
    "studied",
    "built",
    "chased",
    "opened",
    "remembered",
]

OBJECTS = [
    "seventeen silver keys",
    "a jar of morning light",
    "the tide tables from last spring",
    "a map drawn on blue paper",
    "three wooden compasses",
    "the bell above the harbour",
    "a basket of striped apples",
    "the footprints along the pier",
    "a clock that chimed backwards",
    "the seeds in a labelled envelope",
    "a lantern with a green glass shade",
    "the names of distant constellations",
    "a notebook full of weather notes",
    "the rope coiled beside the gate",
    "a teapot painted with tiny boats",
    "the shadows under the orchard wall",
    "a violin case lined with velvet",
    "the postcards from the northern islands",
    "a brass telescope with a loose hinge",
    "the ribbons tied to the market stalls",
]

PLACES = [
    "beside the frozen canal",
    "under the oldest oak in the square",
    "at the end of the narrow pier",
    "inside the glasshouse at dawn",
    "on the steps of the empty observatory",
    "behind the bookshop on the corner",
    "along the path through the pine wood",
    "near the fountain in the market square",
    "at the top of the lighthouse stairs",
    "beside the workshop window",
    "under a sky full of slow clouds",
    "on the bridge over the quiet river",
    "inside the station waiting room",
    "at the edge of the sunflower field",
    "behind the harbour wall",
    "on the roof of the old library",
]

ENDINGS = [
    "while the kettle sang softly in the next room",
    "before the first ferry crossed the water",
    "as the evening bells began to ring",
    "and wrote the result in a small leather book",
    "while a cat watched from the warm windowsill",
    "before the rain reached the rooftops",
    "as the street lamps flickered awake",
    "and smiled at how ordinary the moment felt",
    "while the wind turned the pages by itself",
    "before anyone else had woken up",
    "as the harbour lights reflected in the water",
    "and left a note for whoever came next",
    "while the clock in the tower struck the hour",
    "before the market opened for the day",
    "as a single train passed in the distance",
    "and decided it was enough for one morning",
]


def generate_sentence(rng: secrets.SystemRandom | None = None) -> str:
    """Generate one ASCII sentence, comfortably within the free-tier cap."""
    rng = rng or secrets.SystemRandom()
    sentence = (
        f"{rng.choice(SUBJECTS)} {rng.choice(VERBS)} {rng.choice(OBJECTS)} "
        f"{rng.choice(PLACES)} {rng.choice(ENDINGS)}."
    )
    sentence = sentence[0].upper() + sentence[1:]
    if not sentence.isascii() or "@" in sentence:
        raise ValueError("generated sentence failed the safety check")
    if len(sentence) > FREE_TIER_MAX_MESSAGE_LENGTH:
        raise ValueError("generated sentence exceeds the free-tier limit")
    return sentence


class FluxerError(RuntimeError):
    """An error whose message is safe to print in public CI logs."""


def _validate_https_url(url: str, label: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.netloc:
        raise FluxerError(f"{label} must be an https URL")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise FluxerError(f"{label} must not contain credentials, a query, or a fragment")
    return url.rstrip("/")


def _request_json(
    method: str,
    url: str,
    *,
    token: str | None = None,
    payload: dict | None = None,
) -> tuple[int, dict]:
    data = None
    headers = {
        "Accept": "application/json",
        "User-Agent": "fluxer-random-sentence-selfbot/1.0",
    }
    if token is not None:
        headers["Authorization"] = token
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            body = response.read()
            return response.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        body = exc.read()
        try:
            parsed = json.loads(body) if body else {}
        except (ValueError, UnicodeDecodeError):
            parsed = {}
        return exc.code, parsed if isinstance(parsed, dict) else {}


def discover_api_public(origin: str) -> str:
    status, document = _request_json("GET", f"{origin}/.well-known/fluxer")
    if status != 200:
        raise FluxerError(f"instance discovery failed (HTTP {status})")
    endpoints = document.get("endpoints")
    api_public = endpoints.get("api_public") if isinstance(endpoints, dict) else None
    if not isinstance(api_public, str):
        raise FluxerError("instance discovery did not return endpoints.api_public")
    return _validate_https_url(api_public, "endpoints.api_public")


def _safe_error_code(document: dict) -> str:
    code = document.get("code")
    if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{1,64}", code):
        return code
    return "UNKNOWN_ERROR"


def _delete_message(
    *,
    token: str,
    api_public: str,
    channel_id: str,
    message_id: str,
    sleep=time.sleep,
) -> int:
    """Delete a message we just sent; only returns once Fluxer confirms."""
    url = f"{api_public}/v1/channels/{channel_id}/messages/{message_id}"
    last_status = 0
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            status, document = _request_json("DELETE", url, token=token)
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == MAX_ATTEMPTS:
                raise FluxerError(
                    "message was sent but deleting it failed (network error)"
                ) from None
            sleep(2**attempt)
            continue
        last_status = status
        if 200 <= status < 300:
            return status
        if status == 404:
            # Already gone counts as deleted.
            return status
        if status == 429 or status >= 500:
            if attempt == MAX_ATTEMPTS:
                break
            retry_after = document.get("retry_after")
            delay = retry_after if isinstance(retry_after, (int, float)) else 2**attempt
            sleep(min(max(float(delay), 0.1), 60.0))
            continue
        raise FluxerError(
            "message was sent but deleting it failed "
            f"(HTTP {status}, {_safe_error_code(document)})"
        )
    raise FluxerError(
        f"message was sent but deleting it failed after retries (HTTP {last_status})"
    )


def send_sentence(
    *,
    token: str,
    channel_id: str,
    origin: str,
    sentence: str,
    sleep=time.sleep,
) -> int:
    """Send the sentence, wait for Fluxer to accept it, then delete it.

    Returns the create-message HTTP status. Raises FluxerError if the send
    is rejected, or if the message was sent but could not be deleted.
    """
    if len(sentence) > FREE_TIER_MAX_MESSAGE_LENGTH:
        raise FluxerError("message exceeds the 2,000-character free-tier limit")
    api_public = discover_api_public(origin)
    url = f"{api_public}/v1/channels/{channel_id}/messages"
    payload = {
        "content": sentence,
        # Reused across retries: Fluxer remembers a nonce for 5 minutes and
        # returns the first message instead of posting a duplicate.
        "nonce": uuid.uuid4().hex,
        "allowed_mentions": {"parse": [], "replied_user": False},
        "flags": SUPPRESS_EMBEDS,
    }
    last_status = 0
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            status, document = _request_json("POST", url, token=token, payload=payload)
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == MAX_ATTEMPTS:
                raise FluxerError("network error while sending the message") from None
            sleep(2**attempt)
            continue
        last_status = status
        if 200 <= status < 300:
            message_id = document.get("id")
            if not isinstance(message_id, str) or not re.fullmatch(
                r"[0-9]{5,25}", message_id
            ):
                raise FluxerError(
                    "message was accepted but the response had no message ID, "
                    "so it could not be deleted"
                )
            _delete_message(
                token=token,
                api_public=api_public,
                channel_id=channel_id,
                message_id=message_id,
                sleep=sleep,
            )
            return status
        if status == 429 or status >= 500:
            if attempt == MAX_ATTEMPTS:
                break
            retry_after = document.get("retry_after")
            delay = retry_after if isinstance(retry_after, (int, float)) else 2**attempt
            sleep(min(max(float(delay), 0.1), 60.0))
            continue
        raise FluxerError(
            f"Fluxer rejected the message (HTTP {status}, {_safe_error_code(document)})"
        )
    raise FluxerError(f"Fluxer did not accept the message after retries (HTTP {last_status})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="generate and validate a sentence without sending it",
    )
    args = parser.parse_args(argv)

    sentence = generate_sentence()
    if args.dry_run:
        print(f"Dry run OK: generated a {len(sentence)}-character sentence; nothing sent.")
        return 0

    token = os.environ.get("FLUXER_USER_TOKEN", "").strip()
    channel_id = os.environ.get("FLUXER_CHANNEL_ID", "").strip()
    origin = os.environ.get("FLUXER_INSTANCE_ORIGIN", "").strip() or DEFAULT_INSTANCE_ORIGIN

    if not token.startswith("flx_"):
        print(
            "error: FLUXER_USER_TOKEN is missing or is not a user session token",
            file=sys.stderr,
        )
        return 2
    if not re.fullmatch(r"[0-9]{5,25}", channel_id):
        print("error: FLUXER_CHANNEL_ID is missing or is not numeric", file=sys.stderr)
        return 2

    try:
        origin = _validate_https_url(origin, "FLUXER_INSTANCE_ORIGIN")
        status = send_sentence(
            token=token,
            channel_id=channel_id,
            origin=origin,
            sentence=sentence,
        )
    except FluxerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"Message sent and deleted (HTTP {status}, {len(sentence)} characters).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
