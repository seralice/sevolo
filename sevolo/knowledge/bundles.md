# Multi-file packages and isolation

Use API 2 for isolated tools, commands, labels, providers and interactive frontends. See sandbox for the host request protocol and plugins for trusted in-process APIs. API 1 and legacy extensions have full user privileges. Never switch a package to API 1 to work around a sandbox failure.

## Build a project package

Create .sevolo/packages/hello/lib/ with mkdir -p before using write. Save the following manifest in .sevolo/packages/hello/sevolo.json.

    {"api":2,"name":"hello","version":"1.0.0","entry":"lib/main.py",
     "files":["lib/greeting.py","lib/prefix.txt"]}

In lib/greeting.py use a relative resource path.

    from pathlib import Path

    def greet(name):
        return Path(__file__).with_name("prefix.txt").read_text(encoding="utf-8").strip() + " " + name

Write Hello to lib/prefix.txt. In lib/main.py use a relative import.

    from .greeting import greet

    def setup(ctx):
        ctx.command("hello", greet, "问好")
        ctx.tool({"name":"hello","description":"Greet",
                  "parameters":{"type":"object","properties":{"name":{"type":"string"}}}},
                 lambda args: greet(args.get("name", "world")))
        ctx.ui.status(lambda: "hello")

Entry defaults to plugin.py and may point at a package __init__.py. List all other modules and resources explicitly. Paths use ASCII, forward slashes and no symlinks. Limit the package to 64 payload files, 1 MiB per file and 8 MiB total including the manifest. The approved digest covers every declared file, its path and the manifest.

## Dependencies

For other enabled plugins use requires, e.g. ["helper==1.2.0","workspace"]. These are activation requirements. No other plugin's Python objects are shared. For Python libraries lock every pure Python wheel, including transitive requirements, in the dependencies object mapping full wheel filename to lowercase SHA256. See examples/plugins/text-width. Only zip-importable py3-none-any wheels work. No builds, native extensions, URL requirements or extras. Check metadata and origins. Use sevolo plugin deps NAME@FINGERPRINT [WHEEL_DIRECTORY] to prepare reviewed dependencies from PyPI or a local directory. Startup only uses validated cached bytes.

## Execution and verification

Each registration or callback runs setup in a fresh worker. Windows stages a separate Python runtime and starts a capability-free AppContainer in a one-process Job Object. Isolation failure blocks execution. Linux uses a seccomp allowlist. The default Linux backend needs user namespaces, /usr/bin/bwrap with --disable-userns and libseccomp.so.2. For the optional Docker backend and diagnostics read management. Use private file ACLs. Windows files already readable by apps may be visible. Workers receive no host API keys through their environment. Use the host permission API for approved operations. Commands receive one string, tools receive an argument dict. Both must return text. Badge, panel and status functions run once for registration. Keep setup deterministic. All requests and responses use bounded JSON. Treat even isolated output as untrusted model input. Review arguments for sensitive data.

Test only in disposable project and home directories. Use sevolo plugin list and show the user the files and fingerprint. Let the user choose /enable NAME@FINGERPRINT, optionally with --session. Test /hello Sevolo. Recheck after changing any module, asset or lock. Failed upgrades retain existing registrations. Sevolo source snapshots cover the runtime and guides. They do not roll back external package files or the wheel cache.
