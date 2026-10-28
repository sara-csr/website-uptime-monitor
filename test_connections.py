import json
import os
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

print("Website uptime monitor started.", flush=True)

# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.json"
TOKEN_FILE = BASE_DIR / "zoho_tokens.json"
STATE_FILE = BASE_DIR / "state.json"

UPTIME_API = "https://api.uptimerobot.com/v2/getMonitors"
ZOHO_TOKEN_API = "https://accounts.zoho.com/oauth/v2/token"

CLIQ_API = (
    "https://cliq.zoho.com/api/v2/"
    "channelsbyname/performancereportstareenity/message"
)


# --------------------------------------------------
# JSON HELPERS
# --------------------------------------------------

def load_json(path):
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def save_json(path, data):
    with path.open("w", encoding="utf-8") as file:
        json.dump(data, file, indent=2)


# --------------------------------------------------
# HTTP HELPER
# --------------------------------------------------

def post_form(url, values):
    body = urlencode(values).encode("utf-8")

    request = Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded"
        },
        method="POST"
    )

    try:
        with urlopen(request, timeout=30) as response:
            response_body = response.read().decode(
                "utf-8",
                errors="replace"
            )

        try:
            return json.loads(response_body)
        except json.JSONDecodeError as error:
            raise RuntimeError(
                "The server returned an invalid JSON response."
            ) from error

    except HTTPError as error:
        error_body = error.read().decode(
            "utf-8",
            errors="replace"
        )

        print(
            f"HTTP error {error.code} from {url}",
            flush=True
        )

        try:
            error_data = json.loads(error_body)
            print(
                "Server error:",
                error_data.get(
                    "error",
                    error_data.get("message", "HTTP request rejected")
                ),
                flush=True
            )
        except json.JSONDecodeError:
            print("The server rejected the request.", flush=True)

        raise


# --------------------------------------------------
# ZOHO OAUTH
# --------------------------------------------------

def get_access_token(config):
    print("\nAuthenticating with Zoho...", flush=True)

    client_id = config.get("zoho_client_id")
    client_secret = config.get("zoho_client_secret")

    if not client_id or not client_secret:
        raise RuntimeError(
            "Missing Zoho client credentials in config.json."
        )

    # Prefer the refresh token for unattended GitHub Actions runs.
    if TOKEN_FILE.exists():
        tokens = load_json(TOKEN_FILE)
        refresh_token = tokens.get("refresh_token")

        if refresh_token:
            print("Refreshing Zoho access token...", flush=True)

            response = post_form(
                ZOHO_TOKEN_API,
                {
                    "grant_type": "refresh_token",
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token
                }
            )

            access_token = response.get("access_token")

            if not access_token:
                raise RuntimeError(
                    "Zoho token refresh failed: "
                    + str(response.get("error", "access_token_missing"))
                )

            tokens["access_token"] = access_token
            tokens["expires_at"] = (
                int(time.time())
                + int(response.get("expires_in", 3600))
            )

            save_json(TOKEN_FILE, tokens)

            print("Access token refreshed successfully.", flush=True)
            return access_token

    # Fallback for initial authentication.
    # Authorization codes are short-lived and generally single-use.
    code = config.get("zoho_authorization_code")

    if not code:
        raise RuntimeError(
            "No usable refresh token or authorization code is available."
        )

    print("Exchanging Zoho authorization code...", flush=True)

    response = post_form(
        ZOHO_TOKEN_API,
        {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code
        }
    )

    access_token = response.get("access_token")
    refresh_token = response.get("refresh_token")

    if not access_token:
        raise RuntimeError(
            "Zoho did not issue an access token. Check the authorization "
            "code, client credentials, scope, and data center. Error: "
            + str(response.get("error", "access_token_missing"))
        )

    if not refresh_token:
        raise RuntimeError(
            "Zoho did not issue a refresh token. Check the OAuth "
            "application's offline-access setup."
        )

    save_json(
        TOKEN_FILE,
        {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": (
                int(time.time())
                + int(response.get("expires_in", 3600))
            )
        }
    )

    print("Zoho authentication succeeded.", flush=True)
    return access_token


# --------------------------------------------------
# UPTIMEROBOT MONITOR CHECK
# --------------------------------------------------

def get_status(api_key):
    body = urlencode({
        "api_key": api_key,
        "format": "json"
    }).encode("utf-8")

    request = Request(
        UPTIME_API,
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded"
        },
        method="POST"
    )

    with urlopen(request, timeout=30) as response:
        data = json.loads(
            response.read().decode("utf-8")
        )

    if data.get("stat") != "ok":
        raise RuntimeError(
            "UptimeRobot returned an unsuccessful response."
        )

    monitors = data.get("monitors", [])

    if len(monitors) != 1:
        raise RuntimeError(
            f"Expected one monitor, received {len(monitors)}."
        )

    return int(monitors[0]["status"])


def status_label(status):
    return {
        0: "PAUSED",
        1: "NOT CHECKED YET",
        2: "UP",
        8: "SEEMS DOWN",
        9: "DOWN"
    }.get(status, f"UNKNOWN STATUS ({status})")


def check_monitors(config):
    monitors = config.get("monitors", [])
    results = []
    failures = []

    print("\n" + "=" * 55, flush=True)
    print("CHECKING UPTIMEROBOT MONITORS", flush=True)
    print("=" * 55, flush=True)

    if not monitors:
        raise RuntimeError("No monitors found in config.json.")

    for monitor in monitors:
        name = monitor.get("name", "Unnamed monitor")
        url = monitor.get("url", "")
        api_key = monitor.get("api_key")

        print(f"\nChecking: {name}", flush=True)

        if not api_key:
            print("Result: API key missing", flush=True)
            failures.append(name)
            continue

        try:
            status = get_status(api_key)
            label = status_label(status)

            print(f"Website: {url}", flush=True)
            print(f"Status: {label} ({status})", flush=True)

            results.append({
                "name": name,
                "url": url,
                "status": status,
                "label": label
            })

        except (
            HTTPError,
            URLError,
            TimeoutError,
            json.JSONDecodeError,
            RuntimeError,
            OSError,
            KeyError,
            ValueError
        ) as error:
            print(
                f"API CHECK FAILED for {name}: {error}",
                flush=True
            )
            failures.append(name)

    print("\n" + "-" * 55, flush=True)
    print(
        f"Successful checks: {len(results)}/{len(monitors)}",
        flush=True
    )

    if failures:
        print(
            "Failed monitor checks: " + ", ".join(failures),
            flush=True
        )

    return results, failures


# --------------------------------------------------
# ZOHO CLIQ MESSAGE
# --------------------------------------------------

def send_status_message(access_token, results, heading):
    lines = [heading, ""]

    for result in results:
        status = result["status"]
        name = result["name"]
        label = result["label"]

        if status == 2:
            icon = "✅"
        elif status in (8, 9):
            icon = "❌"
        else:
            icon = "⚠️"

        lines.append(f"{icon} {name}: {label}")

    payload = json.dumps({
        "text": "\n".join(lines)
    }).encode("utf-8")

    request = Request(
        CLIQ_API,
        data=payload,
        headers={
            "Authorization": f"Zoho-oauthtoken {access_token}",
            "Content-Type": "application/json"
        },
        method="POST"
    )

    with urlopen(request, timeout=30) as response:
        response_body = response.read().decode(
            "utf-8",
            errors="replace"
        )
        http_status = response.status

    print(
        f"Cliq HTTP response: {http_status}",
        flush=True
    )

    if not response_body.strip():
        print(
            "Cliq returned an empty response body.",
            flush=True
        )
        return

    try:
        response_data = json.loads(response_body)
    except json.JSONDecodeError:
        raise RuntimeError(
            "Cliq returned a non-JSON response. "
            "The message delivery could not be verified."
        )

    if not isinstance(response_data, dict):
        raise RuntimeError(
            "Cliq returned an unexpected response format."
        )

    # Check common API failure indicators without logging credentials
    # or the complete response body.
    api_status = str(response_data.get("status", "")).lower()
    api_code = str(response_data.get("code", "")).lower()
    api_error = response_data.get("error")

    if (
        api_status in ("failure", "failed", "error")
        or api_code in ("failure", "error")
        or api_error
    ):
        error_detail = (
            response_data.get("message")
            or api_error
            or response_data.get("status")
            or response_data.get("code")
            or "Unknown Cliq API error"
        )

        raise RuntimeError(
            f"Cliq rejected the message: {error_detail}"
        )

    print(
        "Cliq message request completed without a reported API error.",
        flush=True
    )


# --------------------------------------------------
# LOAD PREVIOUS STATE
# --------------------------------------------------

def load_previous_state():
    if not STATE_FILE.exists():
        return {
            "initialized": False,
            "had_failures": False
        }

    try:
        state = load_json(STATE_FILE)

        if not isinstance(state, dict):
            raise ValueError("State file is not a JSON object.")

        return state

    except (OSError, json.JSONDecodeError, ValueError) as error:
        raise RuntimeError(
            f"Cannot read {STATE_FILE.name}: {error}. "
            "Fix or rename the state file before continuing."
        ) from error


# --------------------------------------------------
# MAIN MONITORING LOGIC
# --------------------------------------------------

def main():
    print(f"Project folder: {BASE_DIR}", flush=True)

    if not CONFIG_FILE.exists():
        print("ERROR: config.json was not found.", flush=True)
        return

    try:
        config = load_json(CONFIG_FILE)
    except (json.JSONDecodeError, OSError) as error:
        print(f"ERROR reading config.json: {error}", flush=True)
        return

    monitors = config.get("monitors", [])

    try:
        results, failures = check_monitors(config)

        # Incomplete checks must never be reported as website outages.
        # State is not updated when checks are incomplete.
        if failures or len(results) != len(monitors):
            print(
                "\nMonitoring results are incomplete. "
                "No message or state update will be made.",
                flush=True
            )
            return

        # Only use reliable UP or DOWN results.
        inconclusive = [
            result for result in results
            if result["status"] not in (2, 8, 9)
        ]

        if inconclusive:
            names = ", ".join(
                result["name"] for result in inconclusive
            )

            print(
                "\nInconclusive monitor status for: "
                + names
                + ". No message or state update will be made.",
                flush=True
            )
            return

        has_failures = any(
            result["status"] in (8, 9)
            for result in results
        )

        # Read the manual-run checkbox passed by GitHub Actions.
        send_channel_message = (
            os.getenv("SEND_CHANNEL_MESSAGE", "false")
            .strip()
            .lower()
            in ("true", "1", "yes")
        )

        # GitHub automatically provides this environment variable.
        is_manual_run = (
            os.getenv("GITHUB_EVENT_NAME", "") == "workflow_dispatch"
        )

        print(f"\nManual run: {is_manual_run}", flush=True)
        print(
            "Send message checkbox selected: "
            f"{send_channel_message}",
            flush=True
        )

        previous_state = load_previous_state()

        first_run = not previous_state.get("initialized", False)
        previously_had_failures = previous_state.get(
            "had_failures", False
        )

        heading = None

        if is_manual_run:
            # Checked manual runs always send a summary, even if all sites
            # are UP. Unchecked manual runs never send a message.
            if send_channel_message:
                heading = "📋 MANUAL UPTIME CHECK"
        else:
            # Scheduled runs keep the normal alert and recovery behavior.
            if has_failures:
                heading = "🚨 WEBSITE DOWN ALERT"
            elif previously_had_failures:
                heading = "✅ ALL WEBSITES RECOVERED"
            elif first_run:
                heading = "Website Uptime Status"

        # Unchecked manual runs leave state completely unchanged.
        if is_manual_run and not send_channel_message:
            print(
                "\nManual run completed. Checkbox was unchecked; "
                "no message sent and monitoring state unchanged.",
                flush=True
            )
            return

        if heading:
            print(
                f"\nSending Cliq message: {heading}",
                flush=True
            )

            access_token = get_access_token(config)
            send_status_message(access_token, results, heading)

            print(
                "Notification request completed.",
                flush=True
            )
        else:
            print(
                "\nAll sites remain UP. No message is needed.",
                flush=True
            )

        # Update state only after complete checks and any required
        # notification request has completed without an error.
        save_json(
            STATE_FILE,
            {
                "initialized": True,
                "had_failures": has_failures,
                "statuses": {
                    result["name"]: result["status"]
                    for result in results
                }
            }
        )

        print("Monitoring state saved.", flush=True)

    except HTTPError as error:
        print(
            f"\nHTTP request failed: {error.code}. "
            "Monitoring state was not updated.",
            flush=True
        )

        try:
            body = json.loads(
                error.read().decode("utf-8", errors="replace")
            )

            print(
                "Error code:",
                body.get("code", body.get("error", "unknown")),
                flush=True
            )

            print(
                "Error message:",
                body.get("message", "Request rejected"),
                flush=True
            )
        except (json.JSONDecodeError, OSError):
            pass

    except (
        URLError,
        TimeoutError,
        OSError,
        RuntimeError,
        json.JSONDecodeError,
        KeyError,
        ValueError
    ) as error:
        print(
            f"\nMONITORING RUN FAILED: {error}",
            flush=True
        )
        print("Monitoring state was not updated.", flush=True)


if __name__ == "__main__":
    main()