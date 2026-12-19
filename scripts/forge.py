"""Run a native forge API request under one verified account."""

from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters.merge_guard import MERGE_ENDPOINT, MERGE_MUTATIONS  # noqa: E402


CLIENTS = ("gh", "glab")
HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
VALUE_FLAGS = {
    "-X": "--method", "--method": "--method",
    "-f": "--raw-field", "--raw-field": "--raw-field",
    "-F": "--field", "--field": "--field",
    "--input": "--input", "--output": "--output",
    "-p": "--preview", "--preview": "--preview",
}
SWITCHES = {"--paginate", "--slurp", "--silent"}
MERGE_MUTATION = re.compile("|".join(MERGE_MUTATIONS))
BODY_LIMIT = 4 * 1024 * 1024
OPTION_NAME = re.compile(r"-[A-Za-z]|--[A-Za-z][A-Za-z-]*")
SUPPORTED = ("-X/--method, -f/--raw-field, -F/--field, --input -, --paginate, --silent; "
             "gh only: -p/--preview, --slurp; glab only: --output")
METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"}
AMBIENT = {
    "GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN",
    "GH_HOST", "GH_REPO", "GH_FORCE_TTY", "DEBUG", "GODEBUG",
    "GITLAB_TOKEN", "GITLAB_ACCESS_TOKEN", "GLAB_TOKEN", "OAUTH_TOKEN",
    "GITLAB_HOST", "GITLAB_URI", "GITLAB_API_HOST", "GITLAB_API_PROTOCOL", "GITLAB_SUBFOLDER",
    "GL_HOST", "GLAB_REPO", "GITLAB_REPO", "GITLAB_CI", "CI_JOB_TOKEN", "GIT_CURL_VERBOSE",
    "GLAB_API_PROTOCOL", "API_PROTOCOL", "GLAB_SKIP_TLS_VERIFY", "SKIP_TLS_VERIFY",
    "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR",
}
TRACE_PREFIXES = ("GH_DEBUG", "GLAB_DEBUG", "GLAB_TRACE", "GITLAB_DEBUG", "GIT_TRACE")


class ForgeError(ValueError):
    pass


def selected_account(state: Path, project: str | None, client: str | None,
                     host: str | None, account: str | None) -> tuple[str, str, str]:
    if project is not None:
        if any(value is not None for value in (client, host, account)):
            raise ForgeError("choose a local project binding or an explicit client, host, and account")
        try:
            mappings = json.loads((state / "forge-accounts.json").read_text(encoding="utf-8"))
            selected = mappings["projects"][project]
            if set(selected) != {"client", "host", "account"}:
                raise ValueError
            client, host, account = (selected[key] for key in ("client", "host", "account"))
        except (OSError, KeyError, TypeError, ValueError) as error:
            raise ForgeError("the project has no valid local binding in forge-accounts.json") from error
    if client not in CLIENTS or not isinstance(host, str) or not isinstance(account, str):
        raise ForgeError("specify --client, --host, and --account or choose --project")
    if len(host) > 253 or not all(HOST_LABEL.fullmatch(part) for part in host.split(".")):
        raise ForgeError("the forge host must be a bare hostname")
    if not IDENTIFIER.fullmatch(account):
        raise ForgeError("the forge account must be a username")
    return client, host.lower(), account


def _endpoint(endpoint: str) -> str:
    if not re.match(r"^/?[A-Za-z0-9]", endpoint):
        raise ForgeError("provide the relative API endpoint, for example repos/owner/name")
    decoded = unquote(endpoint)
    if (
        any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in endpoint)
        or "\\" in decoded or any(ord(char) < 32 or ord(char) == 127 for char in decoded)
    ):
        raise ForgeError("provide a valid relative API endpoint")
    for value in (endpoint, decoded):
        parsed = urlsplit(value)
        if parsed.scheme or parsed.netloc or "#" in endpoint or value.startswith("//"):
            raise ForgeError("the API endpoint must stay on the selected host")
    return endpoint.removeprefix("/")


def _normal_path(endpoint: str) -> str:
    path = endpoint.partition("?")[0]
    for _ in range(3):
        path = unquote(path)
    return posixpath.normpath("/" + path).strip("/").casefold()


def _merges(request: list[str]) -> bool:
    flags = request[1:]
    methods = [flags[i + 1] for i, flag in enumerate(flags) if flag == "--method"]
    sends = bool(methods and methods[-1] != "GET") or any(
        flag in ("--raw-field", "--field", "--input") for flag in flags)
    if not sends:
        return False
    return bool(MERGE_ENDPOINT.search(_normal_path(request[0]))) or any(MERGE_MUTATION.search(flag) for flag in flags)


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)


def body_merges(body: bytes) -> bool:
    """Whether a request body streamed with `--input -` holds a merge mutation, including JSON-escaped spellings."""
    text = body.decode("utf-8", errors="replace")
    candidates = [text]
    try:
        candidates.extend(_strings(json.loads(text)))
    except ValueError:
        pass
    return any(MERGE_MUTATION.search(candidate) for candidate in candidates)


def request_body(request: list[str], *, allow_merge: bool = False) -> bytes | None:
    """Read the stdin body when the request streams one, and refuse it when it carries a merge mutation."""
    if "--input" not in request[1:]:
        return None
    body = sys.stdin.buffer.read(BODY_LIMIT + 1)
    if len(body) > BODY_LIMIT:
        raise ForgeError("the request body on stdin is larger than 4 MiB")
    if not allow_merge and body_merges(body):
        raise ForgeError("merging through the API passthrough is blocked; use `harness.py safe-merge`")
    return body


def api_arguments(arguments: list[str], *, allow_merge: bool = False) -> list[str]:
    """Return the native API arguments.

    Merge endpoints are refused unless `allow_merge` is set, which only `safe_merge` does."""
    arguments = arguments[1:] if arguments[:1] == ["--"] else arguments
    endpoint: str | None = None
    flags: list[str] = []
    remaining = iter(arguments)
    for item in remaining:
        if not item.startswith("-") or item == "-":
            if endpoint is not None:
                raise ForgeError("provide exactly one relative API endpoint")
            endpoint = _endpoint(item)
            continue
        flag, separator, value = item.partition("=")
        if flag in SWITCHES and not separator:
            flags.append(flag)
            continue
        key = VALUE_FLAGS.get(flag)
        if key is None:
            # An attached value can carry a secret, so only a plain option name is repeated.
            name = flag if OPTION_NAME.fullmatch(flag) else "flag"
            raise ForgeError(f"unsupported API {name}; supported: {SUPPORTED}")
        value = value if separator else next(remaining, "")
        if not value or (value.startswith("-") and value != "-"):
            raise ForgeError(f"{key} requires a value")
        if key == "--method":
            if "--method" in flags:
                raise ForgeError("repeat --method only once; the helper cannot tell which one the client applies")
            value = value.upper()
            if value not in METHODS:
                raise ForgeError("unsupported HTTP method in scoped command")
        if (
            (key == "--input" and value != "-")
            or (key == "--field" and value.partition("=")[2].startswith("@"))
        ):
            raise ForgeError("read request files in the caller and stream JSON with --input -")
        if key == "--output" and value not in {"json", "ndjson"}:
            raise ForgeError("the API output format must be json or ndjson")
        if key == "--preview" and not re.fullmatch(r"[A-Za-z0-9,-]+", value):
            raise ForgeError("invalid GitHub API preview name")
        flags.extend([key, value])
    if endpoint is None:
        raise ForgeError("provide the relative API endpoint, for example repos/owner/name")
    request = [endpoint, *flags]
    if not allow_merge and _merges(request):
        raise ForgeError("merging through the API passthrough is blocked; use `harness.py safe-merge`")
    return request


def _run(executable: str, arguments: list[str], environment: dict[str, str], *,
         cwd: str | None = None, stdin=None, input: bytes | None = None, timeout: int | None = None):
    try:
        return subprocess.run(
            [executable, *arguments], env=environment, cwd=cwd,
            **({"input": input} if input is not None else {"stdin": stdin}),
            capture_output=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ForgeError("the native forge command could not complete") from error


def run_request(client: str, host: str, account: str, arguments: list[str], *, allow_merge: bool = False) -> int:
    request = api_arguments(arguments, allow_merge=allow_merge)
    body = request_body(request, allow_merge=allow_merge)
    executable = shutil.which(client)
    installed = Path.home() / ".local" / "bin" / client
    if executable is None and installed.is_file() and os.access(installed, os.X_OK):
        executable = str(installed)
    if executable is None:
        raise ForgeError(f"{client} is unavailable on this host")
    environment = {
        key: value for key, value in os.environ.items()
        if key not in AMBIENT and not key.startswith(TRACE_PREFIXES)
    }
    environment.update(
        GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GH_NO_EXTENSION_UPDATE_NOTIFIER="1",
        GLAB_CHECK_UPDATE="false", GLAB_NO_PROMPT="1", GLAB_SEND_TELEMETRY="false",
        GIT_TERMINAL_PROMPT="0", NO_COLOR="1",
    )
    if client == "gh":
        getter = ["auth", "token", "--hostname", host, "--user", account, "--no-refresh"]
        token_key = "GH_TOKEN" if host == "github.com" or host.endswith(".ghe.com") else "GH_ENTERPRISE_TOKEN"
        directory_key, user_key = "GH_CONFIG_DIR", "login"
    else:
        getter = ["config", "get", "token", "--global", "--host", host]
        token_key, directory_key, user_key = "GITLAB_TOKEN", "GLAB_CONFIG_DIR", "username"
    credential = _run(executable, getter, environment, stdin=subprocess.DEVNULL, timeout=30)
    if client == "gh" and credential.returncode and b"unknown flag: --no-refresh" in credential.stderr:
        raise ForgeError("this gh version cannot retrieve credentials without automatic refresh")
    token = credential.stdout.strip()
    if credential.returncode or not token or any(byte <= 32 or byte >= 127 for byte in token):
        raise ForgeError(f"{client} has no usable stored credential for {account} at {host}")

    with tempfile.TemporaryDirectory(prefix="harness-forge-") as directory:
        child = {**environment, directory_key: directory, token_key: token.decode("ascii")}
        if client == "glab":
            # GLab scopes an environment credential to the host selected through
            # GITLAB_HOST. A hostname argument alone leaves an empty store unauthenticated.
            child.update(GITLAB_HOST=host, GITLAB_API_HOST=host, GLAB_API_PROTOCOL="https",
                         GLAB_SKIP_TLS_VERIFY="false")
        api = ["api", "--hostname", host]
        identity = _run(executable, [*api, "user"], child, cwd=directory, stdin=subprocess.DEVNULL, timeout=30)
        try:
            info = json.loads(identity.stdout) if identity.returncode == 0 else None
            observed = info.get(user_key) if isinstance(info, dict) else None
        except (UnicodeError, ValueError):
            observed = None
        if not isinstance(observed, str) or observed.casefold() != account.casefold():
            raise ForgeError(f"could not verify {account} at {host} using its stored {client} credential")
        result = _run(executable, [*api, *request], child, cwd=directory, stdin=subprocess.DEVNULL, input=body)
        stdout = result.stdout.replace(token, b"[redacted]")
        sys.stderr.write(result.stderr.replace(token, b"[redacted]").decode("utf-8", errors="replace"))
    sys.stdout.write(stdout.decode("utf-8", errors="replace"))
    return result.returncode
