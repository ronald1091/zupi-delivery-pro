"""Strict, opt-in helpers for a future Render HTTPS test preview.

These helpers do not enable a server, trust proxy headers, authenticate users,
protect against CSRF on their own, or change existing cookies. A deployment
must validate its own trusted configuration and apply these checks to every
relevant request before relying on them.

Only canonical lower-case, single-label *.onrender.com HTTPS origins are
accepted; custom domains, uppercase names and non-default ports are not.
An explicit :443 is allowed, but is distinct from an origin without a port.
Origin and Host header values must match the configured spelling exactly.
"""

import re


# Accept only DNS-label characters and enforce the 63-byte label limit. Using
# a full match also rejects path, userinfo, wildcard, Unicode, whitespace,
# control characters, query, fragment, and malformed/alternate port syntax.
_RENDER_ORIGIN = re.compile(
    r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.onrender\.com(?::443)?",
    re.ASCII,
)


def is_render_preview_origin(value):
    """Return whether value is a strictly canonical Render HTTPS origin."""
    return type(value) is str and _RENDER_ORIGIN.fullmatch(value) is not None


def is_allowed_origin_header(origin_values, allowed_origin):
    """Validate all raw Origin field values against the trusted origin.

    Pass an API's duplicate-preserving list (such as get_all), not a merged or
    first-only value. Missing, duplicate, ``null`` and noncanonical origins are
    rejected, even when the configured origin is valid.
    """
    if not is_render_preview_origin(allowed_origin):
        return False
    if type(origin_values) not in (list, tuple) or len(origin_values) != 1:
        return False
    origin = origin_values[0]
    return is_render_preview_origin(origin) and origin == allowed_origin


def is_allowed_host_header(host_values, allowed_origin):
    """Validate all raw Host field values against the trusted origin.

    Pass the result of a header API that retains duplicates (e.g. get_all),
    not a merged or first-only header. Exactly one Host field is mandatory.
    Forwarded/X-Forwarded-Host are intentionally ignored. A :443 suffix must
    match the spelling in the allowed origin, just like any other character.
    """
    if not is_render_preview_origin(allowed_origin):
        return False
    if type(host_values) not in (list, tuple) or len(host_values) != 1:
        return False
    host = host_values[0]
    return type(host) is str and host == allowed_origin[len("https://"):]


def preview_cookie_attributes(allowed_origin):
    """Return fixed cookie attributes for a validated HTTPS preview origin.

    Set these on an authenticated session cookie with a safe encoded value.
    No Domain attribute is returned: the cookie is host-only. The caller must
    actually serve requests over HTTPS and is responsible for session expiry,
    rotation and revocation. ValueError is raised for invalid configuration.
    """
    if not is_render_preview_origin(allowed_origin):
        raise ValueError("A canonical Render HTTPS origin is required")
    return "; Path=/; Secure; HttpOnly; SameSite=Strict"
