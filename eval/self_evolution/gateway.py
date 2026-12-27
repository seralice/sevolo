"""Host side. Only this process gets the gateway credentials. No checkout imports."""
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

MAX_CALLS = 14
MAX_BYTES = 2_000_000
MAX_PROMPT_CHARS = 240_000
STAGES = {
    "baseline", "modified", "test-added", "test-executed", "verified", "saved",
    "restarted", "stats-empty", "stats-populated", "recall-injected", "recalled",
}
STOPS = {"unexpected-change", "missing-test", "missing-tool-evidence", "no-proposal", "failed-task", "test-failed",
         "verify-failed", "stats-failed", "save-failed", "recall-failed", "baseline-failed"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def error_category(body):
    """Never print provider-controlled strings or request identifiers."""
    raw = body.lower()
    if b"<html" in raw or b"<!doctype" in raw:
        return "html-response"
    try:
        data = json.loads(body)
    except (ValueError, UnicodeError):
        return "non-json"
    text = json.dumps(data, ensure_ascii=False).lower()
    for tag, hints in (
        ("source-restricted", ("ip not allowed", "ip address", "ip whitelist", "ip 白名单", "ip不在")),
        ("region", ("country", "region", "地区")),
        ("key", ("invalid api key", "invalid_api_key", "incorrect api key", "invalid token", "无效的令牌")),
        ("quota", ("quota", "balance", "额度", "余额")),
        ("model-access", ("model_not_found", "model access", "access to model", "模型权限", "模型访问")),
        ("policy", ("policy", "forbidden", "permission", "禁止")),
    ):
        if any(hint in text for hint in hints):
            return tag
    return "other-json"


def run():
    key, base, model = (os.environ["SEVOLO_" + k].strip() for k in ("API_KEY", "BASE_URL", "MODEL"))
    parsed = urllib.parse.urlsplit(base)
    if (not key or not model or parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.query or parsed.fragment or not parsed.path.rstrip("/").endswith("/v1")):
        raise SystemExit("Check the three environment secrets and HTTPS /v1 base URL")
    endpoint = base.rstrip("/") + "/chat/completions"
    client = urllib.request.build_opener(NoRedirect(), urllib.request.ProxyHandler({}))
    command = ["docker", "run", "--rm", "-i", "--network=none", "--read-only", "--cap-drop=ALL",
               "--security-opt=no-new-privileges", "--pids-limit=128", "--memory=2g", "--cpus=2",
               "--tmpfs=/tmp:rw,exec,nosuid,nodev,size=400m,mode=1777", "sevolo-live:local"]
    calls = chars = 0
    passed = set()
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env={"PATH": os.environ["PATH"]})
    try:
        while line := child.stdout.readline(MAX_BYTES):
            event = json.loads(line)
            stage = event.get("stage")
            if stage in STOPS:
                raise SystemExit("FAIL " + stage)
            if stage in STAGES:
                print("PASS", stage, flush=True)
                passed.add(stage)
                continue
            if "patch" in event:
                # Keep the candidate as inert text, never apply or print it on the host.
                patch = event["patch"]
                if not isinstance(patch, str) or len(patch) > 50000 or key in patch:
                    raise SystemExit("Invalid patch")
                with open(os.path.join(os.environ["RUNNER_TEMP"], "candidate.diff"), "x") as f:
                    f.write(patch)
                continue
            request = event["request"]
            calls += 1
            chars += len(json.dumps(request, ensure_ascii=False))
            if calls > MAX_CALLS or chars > MAX_PROMPT_CHARS:
                raise SystemExit("Model request budget reached")
            payload = {k: request[k] for k in ("messages", "tools", "tool_choice") if k in request}
            payload.update(model=model, stream=False, max_tokens=3500)
            req = urllib.request.Request(endpoint, data=json.dumps(payload).encode(),
                                         headers={"Authorization": "Bearer " + key,
                                                  "User-Agent": "Sevolo/0.1 (GitHub Actions live test)",
                                                  "Accept": "application/json", "Content-Type": "application/json"})
            print("Chat Completions request", calls, flush=True)
            with client.open(req, timeout=100) as response:
                result = json.loads(response.read(MAX_BYTES))
            msg = result["choices"][0]["message"]
            # Strip provider metadata and never forward a reflected credential.
            safe = {k: msg[k] for k in ("content", "role", "tool_calls", "reasoning_content") if k in msg}
            data = json.dumps({"choices": [{"index": 0, "message": safe, "finish_reason":
                               "tool_calls" if msg.get("tool_calls") else "stop"}]}, ensure_ascii=False)
            if key in data:
                raise SystemExit("Credential reflected by gateway")
            child.stdin.write(data.encode() + b"\n")
            child.stdin.flush()
        if child.wait() or passed != STAGES or calls < 2:
            raise SystemExit("Incomplete experiment")
        print("Verified live run. Requests:", calls)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


if __name__ == "__main__":
    try:
        run()
    except urllib.error.HTTPError as exc:
        sys.exit(f"Gateway HTTP {exc.code} category={error_category(exc.read(32768))}")
    except Exception as exc:
        sys.exit("Gateway or container failure: " + type(exc).__name__)
