# CallGraphDB (`cgm`) — Contributor and Agent Guide

Stable rules, commands and gotchas for anyone (human or AI agent) changing this repo.
The website is https://callgraphdb.pp.ua (its source is not in this repository). User docs are in `README.md`; how to *use* the graph is in `.claude/skills/cgm/SKILL.md`.

## 1. Working Rules

- Read the relevant code before editing; keep changes small and match the existing style.
- No new dependencies without a clear reason.
- Never weaken or delete a test to make it pass. Run section 6 before claiming done.
- Everything in the repo is in English.

---

## 2. What `cgm` Is

A standalone CLI, stdio MCP server and local web dashboard for exploring large legacy
PHP codebases (~20k-file monoliths, custom frameworks, no autoloader), plus the JS/TS/Vue
modules next to them. It parses PHP with Tree-sitter, extracts symbols (classes, interfaces, traits, enums, methods,
functions, properties, constants, `file:` top-level code) and edges (`CALLS`,
`EXTENDS`, `IMPLEMENTS`, `USES_TRAIT`, `INCLUDES`, `ROUTE`, `DYNAMIC_UNRESOLVED`) in two passes,
and stores them in SQLite so agents look up definitions, callers and callees instead of
reading whole files.

**Layout.** Everything is in `cgm.py`. Also: `tests/` (public corpus and its golden
dump), `examples/mcp/` (client registrations), `.claude/skills/cgm/` (how to *use* the graph). Per user: `~/.cgm/registry.json` (cached index metrics, so `list`/`status`
never open SQLite) and `~/.cgm/dbs/<project>.sqlite`.

**FQN conventions.** `Class::method`, `Class::$prop`, `Class::NAME` (constants, enum
cases), `global\name` or `Namespace\name` for functions, `file:<relative/path.php>`.
JS/TS/Vue: `file:<path>` (the module), `<path>:name` (top-level function, class, exported
const), `<path>:Class::method` (also a factory's returned function / a store action:
`<path>:useX::name`), an ExtJS class `<path>:App.view.X`; externals `npm:<spec>:<name>`,
`js:<global>` (`js:Ext::getCmp`), and a member of an external call's result
`<external>()::member`.

---

## 3. Hard Constraints

1. **Single file.** All of it (CLI, parser, indexer, persistence, MCP, dashboard,
   embedded SPA) lives in `cgm.py`. Do not split it.
2. **Target-agnostic.** Never run, require or install anything in the target PHP
   project — no composer, no PHP execution, no PHPStan/Psalm. Tolerate syntax errors
   (`has_error`).
3. **Venv, stdlib only.** Run via `.venv/bin/python cgm.py` (Python ≥3.12: PEP 701 f-strings).
   Deps — `tree-sitter`, `tree-sitter-php`, `tree-sitter-javascript`, `tree-sitter-typescript`
   (both JS grammars imported lazily; JS is skipped without them), `mcp` (lazily) — have
   bounded ranges in `pyproject.toml` and tested pins in `requirements.txt`: change both
   together. No new pip packages for server/UI features.
4. **Dashboard is local.** Bind to `127.0.0.1` only — never a `0.0.0.0`/host flag — and
   keep `DashboardRequestHandler.allowed_hosts` enforced on every request (DNS
   rebinding); POSTs also need `X-CGM-Request: 1`, a JSON content type and, if sent, the
   server's own `Origin` incl. port (`_post_rejection`).
5. **Atomic registry.** Write `~/.cgm/registry.json` via a temp file in `~/.cgm/` +
   `os.replace`, and do every load→modify→save under `registry_lock()` (the temp name is
   per-pid, so even two threads of the dashboard collide without it). `~/.cgm` is `0700`.
6. **Tree-sitter memory safety.** Single-pass `TreeCursor` traversal into pure-Python
   `ASTNode` dataclasses; never hold C nodes long-lived or across deep recursion.
7. **Line numbers from `\n` only.** `build_line_offsets` + `bisect` on byte `0x0A`.
   Never `str.splitlines()` — it also splits on form feed and Unicode separators.
8. **Bounded output.** Every query path caps its rows (`DEFAULT_FIND_LIMIT` /
   `DEFAULT_EDGE_LIMIT`, 100) and says when it truncated, with the true total. Cap each
   row too: run `raw_expression` through `_compact_expression`.
9. **Never guess silently.** Ambiguous FQNs: rank, and name the alternatives. Stale file
   hash: say so. Keep `cgm_code`'s `file` argument — it is how alternatives are fetched.
10. **Honest edges.** Unknown receiver → `DYNAMIC_UNRESOLVED` with the raw expression.
    Report resolved edges as three buckets — in-index, external (`is_external`), no
    target (`include $var`); never quote only the headline ratio.
11. **Frozen formats.** `callers`/`callees` keep the `CALL | ` prefix and include every
    edge type; possible callers use `MAYBE |`. Inheritance queries live in `impl`/`uses`.
    A self-test pins this. Dashboard handlers call the structured query functions —
    never re-parse the pipe-delimited CLI text.
12. **One persistence path.** `persist_index` is shared by `run_index` and the self-test.
13. **Deterministic parallel pass 1.** Only plain dataclasses cross the process pool;
    chunks are reassembled in submission order. `--jobs 1` and parallel must produce
    identical symbols and edges, including rowid order.
14. **SQLite bulk settings.** `PRAGMA synchronous = OFF`, `journal_mode = MEMORY`,
    explicit transactions, `ANALYZE` after bulk insert. A full index builds `<db>.tmp.<pid>` and
    `os.replace`s it (`persist_index`) — never write the live DB in place; no `VACUUM` needed.
15. **Validate names that become paths.** `validate_project_name` on every entry point;
    never delete a path outside `CGM_DBS_DIR`.
16. **No `index` over MCP** — agents must not trigger costly re-indexing.

---

## 4. Commands

```bash
.venv/bin/python cgm.py index <project> <path> [--jobs N] [--exclude PAT]... [--incremental]
.venv/bin/python cgm.py list | status <project> | remove <project> [--keep-db]
.venv/bin/python cgm.py find "<query>" [--project P] [--limit N] [--offset N] [--type KIND]
.venv/bin/python cgm.py code "<fqn>" [--project P] [--file PATH] [--line N]
.venv/bin/python cgm.py callers|callees|impl|uses "<fqn>" [--project P] [--limit N] [--offset N]
.venv/bin/python cgm.py trace "<fqn>" [--up|--down] [--depth N] [--to FQN] [--limit N]
.venv/bin/python cgm.py file "<path>" [--project P] [--limit N] [--offset N]
.venv/bin/python cgm.py selftest [--only TEXT | --list | --corpus tests/corpus [--update-golden]]
.venv/bin/python cgm.py serve [--project P]     # stdio MCP server
.venv/bin/python cgm.py ui [--port 8420]        # dashboard on 127.0.0.1
```

Installed with `pipx install .` the command is `cgm` (`pyproject.toml`, `py-modules =
["cgm"]`, entry `cgm:main`); `cgm --version` prints `__version__` and `INDEX_FORMAT`.
Start-up: `python cgm.py` recompiles the whole file every run (~0.12 s of its ~0.15 s);
`cgm` / `python -m cgm` reuse bytecode (~0.06 s). Keep module-level imports to the stdlib
basics — tree_sitter*, multiprocessing, http.server, webbrowser, urllib.request and mcp are
imported where used (`dashboard_handler_class()` builds the handler on first use).
`--project` is optional when one project is registered. `--jobs` defaults to
`min(cpu_count, 8)`; raising it to 10 is not faster. `.cgmignore` is honoured like
`--exclude`. `--limit 0` raises the cap to 10,000 rows (`MAX_LIMIT`) and can emit megabytes.

---

## 5. Gotchas

- **`code` warnings.** `// [cgm warning] declared in N places` (often an IDE stub like
  `.ide_stubs.php` shadowing the real class) → re-run with `--file`. `changed since
  indexing` → re-index before trusting it.
- **External targets.** `(external)` on a callee means it resolved to something not
  indexed (PHP built-in, excluded code, or an inherited built-in member such as
  `Date::getTimestamp` from `DateTime`). `code` will not find it. Don't remove the tag.
- **Possible callers** appear only on the first page of `callers`, only when exactly one
  class declares that method name; otherwise a single count line is printed.
- **`files` table records every scanned file**, including symbol-free ones — otherwise
  `--incremental` treats them as new every run.
- **Old indexes** still answer queries; `--incremental` on one without the `bindings` table
  or the current `index_format` does one full rebuild. A new `bindings` kind, a richer stored
  type or newly parsed files must bump `INDEX_FORMAT` so `--incremental` rebuilds once on its own.
- **`--incremental` drift.** `meta` counts `incremental_runs` / `files_changed_since_full`
  (reset by a full index); `status`, the incremental summary and `cgm_status` print them. A
  changed `routes/*.php`, `config/auth.php`, `*ServiceProvider.php` (`is_global_index_file`) or a
  changed tsconfig/jsconfig/nuxt.config (`config_fingerprint`, content hash) forces a full index.
- **Laravel container** resolution reads `vendor/`: index it, or most of it is lost.
- **Blade is rewritten to PHP** (`blade_to_php`) before parsing; it must keep every newline
  (hash = original bytes). Unknown `@word(` stays text on purpose (CSS, Alpine).
- **View variables** (`('viewvar', '$x')` receivers) are typed in pass 2 from `view_data` /
  `view_composer` bindings; a Livewire view finds its component from `livewire_view` bindings
  (`wire:` actions are `this_method` edges with no `current_class`). `--incremental` does not
  re-resolve an untouched view when its controller or component changes.
- **Nuxt routes** (`add_nuxt_routes`) are `route:PAGE <path>` and Nitro verbs or `ANY`, in
  Laravel's `{x}` form; `PAGE` keeps a page from colliding with a Laravel `GET`.
- **HTTP edges** (kind `http`): a JS call with a literal URL path is a `ROUTE` edge to a
  non-`PAGE` route, matched in pass 2 (`http_edge`, `_http_match`); an unmatched one is dropped,
  not unresolved. `await f<T>(x)` parses as a call of `await f`: use `_JSExtractor._callee`.
- **Routes are not per-file.** `collect_routes` runs after pass 1, appends `route:` symbols
  after all pass-1 rows; `--incremental` rebuilds every route. `route('name')` matches the
  `name=` in the route's signature (`ROUTE_SIGNATURE_NAME`): keep that format.
- **JS/TS/Vue** (`_JSExtractor`, `JSResolver`) feeds the same pass 2. Pass 1 turns an import
  specifier into a base path (relative, tsconfig `paths`, Nuxt `~`/`@`, Vite `@`) or `npm:`;
  pass 2 picks the extension and follows `js_export`/`js_reexport` bindings. `.d.ts`, minified
  files and `public/`/`dist/`/`build/` are not parsed. A `.vue` is one buffer (`vue_script`):
  its `<script>`s in place, template expressions copied to their own offsets behind a `;`, the
  rest blanked; template statements are walked after the script so Options API members
  (`<file>:default::m`) are known. Possible callers stay within the method's language
  (`JS_FILE_SQL`). Quote resolution
  figures from the `PHP:` line of `status`: the headline mixes languages.
- **Form events**: a `templates/` JS file's `{source: 'form', event}` call reaches
  `handleRequest` (and `on<Event>`) of every form whose `getTemplate()` loads it
  (`form_template`/`tpl_include`/`event_method` bindings, pass 2 `form_event_edges`). A stub
  interface may share a form's name: don't filter candidates by `interface_fqns`.
- **Classic scripts and ExtJS**: a file with no `import`/`export` (not `.vue`) gives
  `js_global` bindings for its top-level names; `Ext.define` gives `ext_class`/`ext_alias`. An
  undeclared name in a non-Nuxt file is a `js_global` edge (Nuxt keeps `js_auto`); two bindings
  = unresolved. A function nested anywhere is `<path>:name` only if the file binds the name once
  (`counts`); a factory's returned one is re-pointed via `nested_moved`. Unmatched xtypes drop.
- **Nuxt auto-imports** are read from `nuxt.config.*` by regex (`srcDir`, `modules`, `components`
  dirs, PrimeVue `include`), never run. An undeclared name anywhere in the file (`_js_declared_names`,
  flow-insensitive) is a `js_auto` edge: project export (`nuxt_import` bindings) first, then the
  `npm:` fallback from the Vue/Nuxt/h3/module tables. A new framework module = a `NUXT_MODULE_IMPORTS`
  entry; an unknown module's names stay unresolved on purpose.
- **Call results**: `_js_declared_names` also returns locals bound from a call; only a
  name bound once in the file counts (flow-insensitive). The callee's own edge carries
  `receiver=('js_ret', member)` and `JSResolver.result_member` steps into it in pass 2.
  `_factory`/`_store` lift returned functions to `owner::name` and walk them as themselves
  (`walk(skip=...)` keeps them out of the owner).
- **Edge-level before/after:** run the old `cgm.py` with `HOME=<scratch>` (`~/.cgm` follows
  `HOME`) to index into a throwaway registry, then `ATTACH` both DBs and join `edges` on `id`
  — same files give the same rowids; when the file set changes, compare rows by content.

---

## 6. Verification

After any change to `cgm.py`:

1. **Self-test**: `.venv/bin/python cgm.py selftest` must print `SELF-TEST PASSED: 284/284`.
   Update the count here when checks are added. `--only TEXT` / `--list` run or list checks.
2. **Corpus**: `.venv/bin/python cgm.py selftest --corpus tests/corpus` must print
   `CORPUS MATCHES GOLDEN`. A change to extraction or resolution diffs `tests/golden.tsv`; if
   intended, re-run with `--update-golden` and say in the commit which rows moved and why.
3. **Pass 1 or pool changes**: index a real project with `--jobs 1` and in parallel; symbols and
   edges must match, including rowid order.
4. **MCP or dashboard changes**: restart `serve`, edit an indexed file and run `cgm_code` on it:
   the stale warning must appear. A request with a foreign `Host` must get `403`.
