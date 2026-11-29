# plugin-kit

`dock_plugin`: the stdlib-only plumbing that dock container plugins share (the stdio JSON-RPC loop, cancel, safe files, a cancellable HTTP request, env parsing). A plugin declares `kit = "dock_plugin"` in its plugin.toml and dock adds this kit to the plugin when it installs it; the kit here is the one place to edit.

- Edit `dock_plugin/`, run the plugins' tests (they import it through a path dependency), then reinstall the plugins.
- `make plugin-kit-check` lints and type-checks; `make plugin-kit-test` runs the tests.

How to build a plugin on the kit, what belongs in it and the API: [docs/PLUGINS.md](../../docs/PLUGINS.md).
