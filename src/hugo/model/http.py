"""The only code that opens a connection to a model server.

It connects to exactly one `LoopbackAddress`, checked when the config was loaded, with the
standard library's HTTP client, which follows no redirect and reads no proxy setting. So a
request goes to this machine and nowhere else, and a redirect comes back as a failed answer.
"""

import http.client
import json
from typing import Any

from hugo.config import LoopbackAddress, ModelConfig

# Ollama and llama-server both say this when a prompt does not fit the context window.
_CONTEXT_OVERFLOW_MARKERS = ("exceeds the available context size", "context size has been exceeded")


class ModelError(Exception):
    """The model server could not give a usable answer. The message never quotes a prompt."""


class ModelTimeoutError(ModelError):
    """The model server did not answer within the configured timeout."""


class ContextOverflowError(ModelError):
    """The prompt does not fit in the context window, and the server refused it."""


class ModelUnreachableError(ModelError):
    """Nothing answered at the model server's address: no server runs there."""


class LocalModelError(ModelError):
    """The configured model is not a model file on this machine, so nothing was sent to it."""


class ModelMissingError(LocalModelError):
    """A server answers at the address, but it does not serve the configured model: it lists
    none or others, or it is not the kind of server the config names. Its message is built by
    code and names the cause, for `hugo model check`, the worker's log, and The Hub."""


def failure_cause(exc: BaseException) -> str:
    """Why the model could not be used, in words safe to log and show: the message of an
    error whose text code builds (the address, the model, the model list), else its class."""
    if isinstance(exc, LocalModelError | ModelUnreachableError | ModelTimeoutError):
        return f"{type(exc).__name__}: {exc}"[:200]
    return type(exc).__name__


def server_name(address: LoopbackAddress) -> str:
    """The address as people write it: `127.0.0.1:11434`, or `[::1]:11434`."""
    host = f"[{address.host}]" if ":" in address.host else address.host
    return f"{host}:{address.port}"


def send_json(
    address: LoopbackAddress,
    config: ModelConfig,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> dict[str, Any]:
    """Send one request to exactly `address` and decode the JSON answer.

    An error answer from the server raises `ModelError` (or `ContextOverflowError`), with the
    server's own error text, never the request.
    """
    where = server_name(address)
    connection = http.client.HTTPConnection(
        address.host, address.port, timeout=config.connect_timeout_s
    )
    try:
        try:
            connection.connect()
            if connection.sock is not None:
                connection.sock.settimeout(config.request_timeout_s)
            payload = None if body is None else json.dumps(body).encode("utf-8")
            headers = {} if body is None else {"Content-Type": "application/json"}
            connection.request(method, path, body=payload, headers=headers)
            response = connection.getresponse()
            data = response.read()
        except TimeoutError as exc:
            raise ModelTimeoutError(f"timed out talking to the model server at {where}") from exc
        except OSError as exc:
            raise ModelUnreachableError(
                f"cannot reach the model server at {where}: {exc.strerror or type(exc).__name__}"
            ) from exc
        except http.client.HTTPException as exc:
            raise ModelError(f"HTTP error from the model server: {type(exc).__name__}") from exc
    finally:
        connection.close()
    try:
        decoded = json.loads(data)
    except json.JSONDecodeError as exc:
        raise ModelError(f"the model server returned non-JSON (status {response.status})") from exc
    if not isinstance(decoded, dict):
        raise ModelError("the model server returned an unexpected JSON shape")
    error = server_error(decoded)
    if error is not None:
        if any(marker in error for marker in _CONTEXT_OVERFLOW_MARKERS):
            raise ContextOverflowError(f"the prompt does not fit the context window: {error}")
        raise ModelError(f"the model server returned an error: {error}")
    if response.status != 200:
        raise ModelError(f"the model server returned HTTP {response.status}")
    return decoded


def server_error(decoded: dict[str, Any]) -> str | None:
    """The error text in an Ollama (`{"error": "..."}`) or OpenAI-style answer, if any."""
    error = decoded.get("error")
    if error is None:
        return None
    if isinstance(error, dict):
        return str(error.get("message") or error.get("type") or "unknown error")[:300]
    return str(error)[:300]
