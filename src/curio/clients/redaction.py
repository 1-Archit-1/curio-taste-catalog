"""Keep API keys out of HTTP client logs (ADR 0002).

httpx logs every request URL at INFO, and TMDB v3 keys travel as an `api_key` query parameter.
httpcore logs request headers at DEBUG. `install_log_redaction` scrubs the first and silences
the second, and does the same for `httpx2`/`httpcore2`, which the LLM SDKs use.
"""

import logging
import re

_SECRET_PARAM = re.compile(r"(?i)\b(api_key|key|access_token)=[^&\s\"']+")
_BEARER = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]+")
_HEADER = re.compile(
    r"(?i)\(b?['\"](authorization|x-goog-api-key|x-api-key)['\"],\s*b?['\"][^'\"]*['\"]\)"
)


def redact(text: str) -> str:
    text = _SECRET_PARAM.sub(r"\1=[REDACTED]", text)
    text = _BEARER.sub(r"\1 [REDACTED]", text)
    return _HEADER.sub(r"('\1', '[REDACTED]')", text)


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = None
        return True


def install_log_redaction() -> None:
    """Idempotent. Call once when a client that carries credentials is created.

    The LLM provider SDKs (#23) use `httpx2` and `httpcore2`, which log the same way.
    """
    for name in ("httpx", "httpx2"):
        http_logger = logging.getLogger(name)
        if not any(isinstance(f, RedactingFilter) for f in http_logger.filters):
            http_logger.addFilter(RedactingFilter())
    # httpcore's DEBUG output includes raw request headers.
    for name in ("httpcore", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)


# The Simkl callback URL carries the one-time authorization `code` and the `state`.
_OAUTH_CALLBACK_PARAM = re.compile(r"(?i)([?&])(code|state)=[^&\s\"']+")


class AccessLogRedactingFilter(logging.Filter):
    """Scrub OAuth callback parameters from uvicorn's access log lines.

    uvicorn logs `(client, method, path, http_version, status)` as the record's args and its
    formatter unpacks them, so the path is replaced inside the args, not by rewriting the message.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple):
            record.args = tuple(
                _OAUTH_CALLBACK_PARAM.sub(r"\1\2=[REDACTED]", a) if isinstance(a, str) else a
                for a in args
            )
        return True


def install_access_log_redaction() -> None:
    """Idempotent. Call when the API is built."""
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, AccessLogRedactingFilter) for f in access_logger.filters):
        access_logger.addFilter(AccessLogRedactingFilter())
